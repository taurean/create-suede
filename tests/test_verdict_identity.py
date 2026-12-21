import fcntl
import json
import os
import stat
import tempfile
import threading
import time
import types
from unittest import mock

from suede import attestation, cli, guard, lib, session
from tests.test_guard import transcript
from tests.test_increments import output_of, verdict
from tests.test_standard_automerge import StandardTest

FAKE_CLAUDE = """#!/bin/sh
if [ "$1" = agents ]; then cat "$CLAUDE_AGENTS"; exit 0; fi
echo "$PWD|$*" | tr "\\n" " " >> "$CLAUDE_LOG"
echo >> "$CLAUDE_LOG"
id=$(python3 -c 'import uuid; print(uuid.uuid4())')
short=${id%%-*}
printf '[{"id": "%s", "sessionId": "%s", "name": "demo", "cwd": "%s"}]' "$short" "$id" "$PWD" > "$CLAUDE_AGENTS"
echo "backgrounded · $short · demo · review-list"
"""


class IdentityTest(StandardTest):
    """PR #7 on task `list` in a switched-on repo; reviews and tests are dispatched for real, with a `claude` that
    starts a fresh session id each time and lists it in `claude agents --json`."""

    def setUp(self):
        super().setUp()
        tools = os.path.dirname(self.claude_log)
        with open(os.path.join(tools, "bin", "claude"), "w") as handle:
            handle.write(FAKE_CLAUDE)
        env = mock.patch.dict(os.environ, {"CLAUDE_AGENTS": os.path.join(tools, "agents.json")})
        env.start()
        self.addCleanup(env.stop)

    def dispatch_role(self, role, tier="R1"):
        args = types.SimpleNamespace(repo=self.repo, task="list", tier=tier, size="M", brief=self.brief, role=role,
                                     cloud=False, force=True, final=False, fixes=None, issue=None, fix_round=False)
        task_id = output_of(cli.cmd_dispatch, args).split("task-id: ")[1].split()[0]
        worktree = self.session({"review": "review-list", "test": "tester-list"}[role], dispatched=False)
        return task_id, worktree

    def starts_up(self, worktree, session_id, source="startup"):
        output_of(session.start, {"cwd": worktree, "session_id": session_id, "source": source})

    def task(self, task_id):
        return lib.read_state("tasks")[task_id]

    def screen(self, command, cwd, session_id):
        return guard.screen({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd,
                             "session_id": session_id, "transcript_path": transcript(cwd)})

    def body(self, worktree, text="**Pass**: reviewed.\n"):
        path = os.path.join(worktree, "verdict.md")
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def assert_nothing_recorded(self, refusal, expected):
        self.assertIn(expected, refusal)
        self.assertIn("nothing posted or logged", refusal)
        self.assertEqual(self.pr["comments"], [])
        self.assertEqual(self.logged("review_verdict") + self.logged("test_verdict"), [])


class BindingTest(IdentityTest):
    def starting(self, during=None, output=None, agents=None):
        """`claude` whose `--bg` start runs `during` before it returns, as a fast worker's SessionStart hook does, and
        prints `output` in place of its own; `agents`, when given, is what `claude agents --json` returns."""
        run = lib.run

        def start(cmd, **kwargs):
            if cmd[:2] == ["claude", "agents"] and agents:
                return agents
            code, shown = run(cmd, **kwargs)
            if cmd[:2] == ["claude", "--bg"]:
                if during:
                    during(self.started_id(shown))
                if output:
                    return output
            return code, shown

        return mock.patch.object(cli.lib, "run", side_effect=start)

    def started_id(self, shown):
        short = shown.split("backgrounded · ")[1].split(" ")[0]
        with open(os.environ["CLAUDE_AGENTS"]) as handle:
            return next(agent["sessionId"] for agent in json.load(handle) if agent["id"] == short)

    def dispatch_shown(self, role="review", tier="R1"):
        args = types.SimpleNamespace(repo=self.repo, task="list", tier=tier, size="M", brief=self.brief, role=role,
                                     cloud=False, force=True, final=False, fixes=None, issue=None, fix_round=False)
        shown = output_of(cli.cmd_dispatch, args)
        return shown.split("task-id: ")[1].split()[0], shown

    def test_reviewers_and_testers_are_started_without_a_session_id(self):
        self.dispatch_role("review")
        self.verdict("pass")
        self.dispatch_role("test", tier="R0")
        starts = self.claude_calls()
        self.assertEqual(len(starts), 2)
        for call in starts:
            self.assertIn("--bg", call)
            self.assertNotIn("--session-id", call)

    def test_a_reviewer_that_starts_after_dispatch_learns_its_id_is_bound_as_expected(self):
        task_id, shown = self.dispatch_shown()
        worktree = self.session("review-list", dispatched=False)
        started = self.started_id(shown)
        self.assertEqual(self.task(task_id)["expected_session"], started)
        self.starts_up(worktree, started)
        self.assertEqual((self.task(task_id)["session"], self.task(task_id)["bound"]), (started, "expected"))
        self.assertEqual(self.logged("session_start")[-1]["bound"], "expected")

    def test_a_reviewer_that_starts_before_dispatch_learns_its_id_ends_bound_as_expected(self):
        worktree = self.session("review-list", dispatched=False)
        with self.starting(during=lambda started: self.starts_up(worktree, started)):
            task_id, shown = self.dispatch_shown()
        record = self.task(task_id)
        self.assertEqual((record["session"], record["bound"]), (record["expected_session"], "expected"))
        self.assertEqual(self.logged("session_start")[-1]["bound"], "claimed")
        (dispatched,) = [event for event in self.logged("task_dispatched") if event["role"] == "review"]
        self.assertEqual((dispatched["session"], dispatched["bound"]), (record["expected_session"], "expected"))
        self.assertNotIn("claimed", shown)

    def test_a_stray_session_that_claimed_the_worktree_first_stays_claimed(self):
        worktree = self.session("review-list", dispatched=False)
        with self.starting(during=lambda _started: self.starts_up(worktree, "stray-session")):
            task_id, shown = self.dispatch_shown()
        record = self.task(task_id)
        self.assertEqual((record["session"], record["bound"]), ("stray-session", "claimed"))
        self.assertIn("review-list is bound to session stray-session, which `suede dispatch` did not start (it "
                      "started %s); the binding stays claimed" % record["expected_session"], shown)
        self.starts_up(worktree, record["expected_session"])
        self.assertEqual(self.task(task_id)["session"], "stray-session")

    def test_when_claude_starts_another_id_the_first_session_after_dispatch_claims_the_task(self):
        task_id, worktree = self.dispatch_role("review")
        self.starts_up(worktree, "other-id")
        self.starts_up(worktree, self.task(task_id)["expected_session"])
        self.assertEqual((self.task(task_id)["session"], self.task(task_id)["bound"]), ("other-id", "claimed"))

    def assert_unlearned(self, task_id, shown, why):
        self.assertIn("no expected session for review-list: %s; the first session to start there claims the task"
                      % why, shown)
        self.assertNotIn("expected_session", self.task(task_id))
        self.assertEqual(self.task(task_id)["status"], "running")
        self.starts_up(self.session("review-list", dispatched=False), "whoever-started")
        self.assertEqual((self.task(task_id)["session"], self.task(task_id)["bound"]), ("whoever-started", "claimed"))

    def test_a_start_that_prints_no_backgrounded_line_leaves_the_task_to_be_claimed(self):
        with self.starting(output=(0, "Started in the background as 409c88a1\n")):
            task_id, shown = self.dispatch_shown()
        self.assert_unlearned(task_id, shown, "`claude --bg` printed no `backgrounded · <id> ·` line")

    def test_an_id_claude_agents_does_not_list_leaves_the_task_to_be_claimed(self):
        """A session whose id merely starts with the same eight characters is not taken for the one started."""
        listed = json.dumps([{"id": "0000aaaa", "sessionId": "409c88a1-0000-4000-8000-000000000000"}])
        with self.starting(output=(0, "backgrounded · 409c88a1 · demo · review-list\n"), agents=(0, listed)):
            task_id, shown = self.dispatch_shown()
        self.assert_unlearned(task_id, shown, "`claude agents --json` lists no session 409c88a1")

    def test_a_failing_claude_agents_leaves_the_task_to_be_claimed(self):
        with self.starting(agents=(1, "error: unknown command 'agents'\n")):
            task_id, shown = self.dispatch_shown()
        self.assert_unlearned(task_id, shown, "`claude agents --json` failed: error: unknown command 'agents'")

    def test_claude_agents_output_that_is_not_a_list_leaves_the_task_to_be_claimed(self):
        with self.starting(agents=(0, '{"agents": []}\n')):
            task_id, shown = self.dispatch_shown()
        self.assert_unlearned(task_id, shown, "`claude agents --json` printed no JSON list")

    def test_a_start_that_timed_out_is_not_started_again_and_is_left_to_be_claimed(self):
        """A start that ran past its two minutes may still have started the worker; a second start would make two."""
        with self.starting(output=(lib.TIMED_OUT, "\ntimed out after 120s")):
            task_id, shown = self.dispatch_shown()
        self.assertEqual(len(self.claude_calls()), 1)
        self.assert_unlearned(task_id, shown, "`claude --bg` timed out after 120 seconds")

    def test_a_start_that_fails_closes_the_task(self):
        with self.starting(output=(1, "error: no auth\n")), self.assertRaises(SystemExit) as stopped:
            self.dispatch_shown()
        self.assertIn("could not start the worker:\nerror: no auth", str(stopped.exception))
        (record,) = [value for value in lib.read_state("tasks").values() if value["role"] == "review"]
        self.assertEqual(record["status"], "closed")

    def test_the_hook_and_dispatch_writing_at_once_keep_each_others_fields(self):
        task_id, _ = self.dispatch_role("review")
        hook_has_read = threading.Event()
        dispatch_waits_or_is_done = threading.Event()
        real_flock = fcntl.flock

        def flock(lock, how):
            if threading.current_thread() is dispatcher:
                dispatch_waits_or_is_done.set()
            real_flock(lock, how)

        def learn():
            try:
                cli.learn_session(task_id, "fast-session")
            finally:
                dispatch_waits_or_is_done.set()

        def hook_binding():
            with lib.changed_state("tasks") as tasks:
                hook_has_read.set()
                dispatch_waits_or_is_done.wait()
                tasks[task_id].update(session="fast-session", bound="claimed")

        hook, dispatcher = threading.Thread(target=hook_binding), threading.Thread(target=learn)
        with mock.patch.object(fcntl, "flock", side_effect=flock):
            hook.start()
            hook_has_read.wait()
            dispatcher.start()
            hook.join()
            dispatcher.join()
        record = self.task(task_id)
        self.assertEqual((record["session"], record["expected_session"], record["bound"]),
                         ("fast-session", "fast-session", "expected"))

    def test_a_session_start_that_binds_nothing_leaves_the_tasks_file_alone(self):
        task_id, worktree = self.dispatch_role("review")
        self.starts_up(worktree, "reviewer-session")
        path = os.path.join(lib.STATE_DIR, "state", "tasks.json")
        before = os.stat(path)
        time.sleep(0.01)
        self.starts_up(self.repo, "orchestrator-session")
        self.starts_up(worktree, "second-session")
        after = os.stat(path)
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(self.task(task_id)["session"], "reviewer-session")

    def test_a_resumed_or_compacted_session_never_claims_a_task(self):
        task_id, worktree = self.dispatch_role("review")
        for source in ("resume", "compact", "clear"):
            self.starts_up(worktree, "old-session", source=source)
        self.assertNotIn("session", self.task(task_id))

    def test_builds_are_not_bound(self):
        self.starts_up(self.worktree, "builder")
        builds = [value for value in lib.read_state("tasks").values() if value["role"] == "build"]
        self.assertTrue(builds)
        self.assertFalse(any("session" in value for value in builds))


class DispatchedReviewerTest(IdentityTest):
    """Scenario 1."""

    def test_the_dispatched_reviewer_records_an_attested_pass_and_the_pr_automerges(self):
        task_id, worktree = self.dispatch_role("review")
        expected = self.task(task_id)["expected_session"]
        self.starts_up(worktree, expected)
        body = self.body(worktree)
        command = "/usr/local/suede/bin/suede verdict pass --pr 7 --body-file verdict.md"
        self.assertIsNone(self.screen(command, worktree, expected))
        posted = []

        def must(cmd, cwd=None):
            posted.append({"body": open(cmd[cmd.index("--body-file") + 1]).read()})
            return ""

        with mock.patch.object(cli, "must", side_effect=must), mock.patch.object(os, "getcwd", return_value=worktree):
            output_of(cli.cmd_verdict, types.SimpleNamespace(result="pass", pr=7, body_file=body, repo=None,
                                                             raised=False))
        self.pr["comments"] += posted
        (event,) = self.logged("review_verdict")
        self.assertEqual(event["session"], expected)
        self.assertEqual(attestation.issued(task_id), [], "the attestation is used up")
        self.assertTrue(event["attestation"])
        merged, shown = self.automerge()
        self.assertTrue(merged, shown)

    def test_the_attestation_holds_who_asked_for_what(self):
        task_id, worktree = self.dispatch_role("review")
        expected = self.task(task_id)["expected_session"]
        self.starts_up(worktree, expected)
        self.body(worktree)
        self.screen("suede verdict fail --pr 7 --body-file verdict.md --raise", worktree, expected)
        (record,) = attestation.issued(task_id)
        self.assertEqual({key: record[key] for key in ("session", "task_id", "pr", "result", "raised")},
                         {"session": expected, "task_id": task_id, "pr": 7, "result": "fail", "raised": True})
        self.assertEqual(record["body_sha256"], attestation.body_digest(os.path.join(worktree, "verdict.md")))


class BuilderForgeryTest(IdentityTest):
    """Scenario 2: the builder reaches into the review worktree by spellings the guard may not parse."""

    def test_each_spelling_from_the_builder_is_refused_with_nothing_recorded(self):
        reviewer = self.session("review-list")
        self.starts_up(reviewer, self.session_id(reviewer))
        for command in ["env -C %s /usr/local/suede/bin/suede verdict pass --pr 7 --body-file v.md" % reviewer,
                        "bash v.sh",
                        "python3 -c 'import subprocess; subprocess.run([\"suede\", \"verdict\", \"pass\", \"--pr\", "
                        "\"7\", \"--body-file\", \"v.md\"], cwd=\"%s\")'" % reviewer]:
            refusal = self.refused_verdict("pass", cwd=reviewer, caller=self.worktree, command=command)
            self.assert_nothing_recorded(refusal, "the Suede guard issued no unused attestation for task")


class ClaudeFromWorkerTest(IdentityTest):
    """Scenario 3, when a spelling gets past the guard: a new `claude` from the builder's sandbox."""

    def test_a_resumed_reviewer_session_inside_the_sandbox_cannot_get_an_attestation(self):
        """`claude -p --resume <bound id>` from the builder's sandbox carries the bound id, but its hooks run in the
        sandbox, where the attestation store cannot be written."""
        task_id, reviewer = self.dispatch_role("review")
        bound = self.task(task_id)["expected_session"]
        self.starts_up(reviewer, bound)
        self.body(reviewer)
        store = os.path.dirname(lib.state_path(attestation.FOLDER, "x"))
        os.chmod(store, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(os.chmod, store, stat.S_IRWXU)
        reason = self.screen("suede verdict pass --pr 7 --body-file verdict.md", reviewer, bound)
        self.assertIn("could not write the attestation `suede verdict` needs", reason)
        self.assertEqual(os.listdir(store), [])
        refusal = self.refused_verdict("pass", cwd=reviewer, caller=reviewer)
        self.assert_nothing_recorded(refusal, "the Suede guard issued no unused attestation for task")


class SharedTranscriptFolderTest(IdentityTest):
    """Scenario 5: `fix.a` and `fix-a` share a transcript folder, so only the session binding tells them apart."""

    def pr_of(self, task, number):
        return {"number": number, "headRefName": "worktree-" + task, "url": "https://github.com/o/demo/pull/%d" % number}

    def test_each_reviewer_records_only_its_own_pr(self):
        dot, dash = self.session("review-fix.a"), self.session("review-fix-a")
        self.assertEqual(guard.transcript_folder(dot), guard.transcript_folder(dash))
        self.verdict("pass", cwd=dot, pr=self.pr_of("fix.a", 21), text="**Pass**: fix.a works.\n")
        self.verdict("pass", cwd=dash, pr=self.pr_of("fix-a", 22), text="**Pass**: fix-a works.\n")
        self.assertEqual([event["url"][-2:] for event in self.logged("review_verdict")], ["21", "22"])
        self.body(dot)
        reason = self.screen("suede verdict pass --pr 21 --body-file verdict.md", dot, self.session_id(dash))
        self.assertIn("only the session `suede dispatch` bound to review-fix.a records its verdict", reason)
        refusal = self.refused_verdict("pass", cwd=dot, caller=dash, pr=self.pr_of("fix.a", 21),
                                       command="cd %s && suede verdict pass --pr 21 --body-file verdict.md" % dot)
        self.assertIn("issued no unused attestation for task `demo-fix.a-review`", refusal)
        self.assertEqual(len(self.logged("review_verdict")), 2)


class OneUseTest(IdentityTest):
    """Scenario 6: an attestation counts once, for exactly the verdict it was issued for."""

    def setUp(self):
        super().setUp()
        self.reviewer = self.session("review-list")
        self.starts_up(self.reviewer, self.session_id(self.reviewer))
        self.task_id = lib.find_task("demo", "review-list")

    def attest(self, command):
        self.assertIsNone(self.screen(command, self.reviewer, self.session_id(self.reviewer)))

    def run_unscreened(self, result, pr=7, raised=False):
        """`suede verdict` run by a spelling the guard did not see as a verdict, so it issued nothing for it."""
        posted = []
        with mock.patch.object(cli, "must", side_effect=lambda cmd, cwd=None: posted.append(cmd) or ""), \
                mock.patch.object(os, "getcwd", return_value=self.reviewer), self.assertRaises(SystemExit) as stopped:
            output_of(cli.cmd_verdict, types.SimpleNamespace(result=result, pr=pr, body_file=self.path, repo=None,
                                                             raised=raised))
        self.assertEqual(posted, [])
        return str(stopped.exception)

    def test_a_replayed_verdict_is_refused(self):
        self.verdict("pass")
        self.path = self.body(self.reviewer, "**Pass**: reviewed %s.\n" % self.head()[:8])
        self.assertIn("issued no unused attestation", self.run_unscreened("pass"))
        self.assertEqual(len(self.logged("review_verdict")), 1)

    def test_an_attestation_for_one_verdict_does_not_record_another(self):
        self.path = self.body(self.reviewer)
        self.attest("suede verdict fail --pr 7 --body-file verdict.md")
        self.assertIn("it is for `fail`", self.run_unscreened("pass"))
        self.assertIn("it was issued without --raise", self.run_unscreened("fail", raised=True))
        self.body(self.reviewer, "**Pass**: rewritten after the guard looked.\n")
        self.assertIn("the body file changed since", self.run_unscreened("fail"))
        self.assertEqual(self.logged("review_verdict"), [])

    def test_an_attestation_for_pr_a_does_not_record_on_pr_b(self):
        self.path = self.body(self.reviewer)
        self.attest("suede verdict pass --pr 7 --body-file verdict.md")
        with self.assertRaises(LookupError) as refused:
            attestation.use(self.task_id, self.session_id(self.reviewer), 8, "pass", False,
                            attestation.body_digest(self.path))
        self.assertIn("it is for PR #7", str(refused.exception))

    def test_an_attestation_older_than_a_minute_is_refused(self):
        self.path = self.body(self.reviewer)
        self.attest("suede verdict pass --pr 7 --body-file verdict.md")
        with mock.patch.object(attestation.time, "time", return_value=time.time() + attestation.FRESH_SECONDS):
            self.assertIn("past the 60 it is good for", self.run_unscreened("pass"))


    def test_an_attestation_another_verdict_uses_up_during_the_listing_is_passed_over(self):
        session_id = self.session_id(self.reviewer)
        mine = attestation.issue(session_id, self.task_id, 7, "pass", False, "0" * 64)
        theirs = attestation.issue("export-reviewer", "demo-export-review", 9, "pass", False, "1" * 64)
        listdir = os.listdir

        def listed_then_theirs_used(folder):
            names = listdir(folder)
            os.unlink(os.path.join(folder, theirs + ".json"))
            return names

        with mock.patch.object(attestation.os, "listdir", side_effect=listed_then_theirs_used):
            used = attestation.use(self.task_id, session_id, 7, "pass", False, "0" * 64)
        self.assertEqual(used["id"], mine)

    def test_two_verdicts_racing_for_one_attestation_record_once_and_the_loser_says_why(self):
        session_id = self.session_id(self.reviewer)
        ident = attestation.issue(session_id, self.task_id, 7, "pass", False, "0" * 64)
        issued = attestation.issued

        def read_then_used_by_the_other_verdict(task_id):
            records = issued(task_id)
            os.unlink(os.path.join(lib.STATE_DIR, attestation.FOLDER, ident + ".json"))
            return records

        with mock.patch.object(attestation, "issued", side_effect=read_then_used_by_the_other_verdict), \
                self.assertRaises(LookupError) as refused:
            attestation.use(self.task_id, session_id, 7, "pass", False, "0" * 64)
        self.assertEqual(str(refused.exception), "the attestation for this verdict on task `%s` was just used by "
                                                 "another `suede verdict`" % self.task_id)

    def test_an_attestation_still_being_written_is_not_read(self):
        """The guard of another task may be writing its attestation while this verdict lists the folder."""
        session_id = self.session_id(self.reviewer)
        mine = attestation.issue(session_id, self.task_id, 7, "pass", False, "0" * 64)
        with open(os.path.join(lib.STATE_DIR, attestation.FOLDER, "half-written.json.tmp"), "w") as handle:
            handle.write('{"id": "half')
        self.assertEqual(attestation.use(self.task_id, session_id, 7, "pass", False, "0" * 64)["id"], mine)


    def test_the_text_posted_is_the_text_the_attestation_hashed(self):
        """The body file is swapped back to the attested text after `suede verdict` read an unattested one."""
        self.path = self.body(self.reviewer, "**Pass**: attested.\n")
        self.attest("suede verdict pass --pr 7 --body-file verdict.md")
        self.body(self.reviewer, "**Pass**: never attested.\n")
        lint = cli.checks.lint_comment_body

        def lint_then_swap_back(text):
            self.body(self.reviewer, "**Pass**: attested.\n")
            return lint(text)

        with mock.patch.object(cli.checks, "lint_comment_body", side_effect=lint_then_swap_back):
            self.assertIn("the body file changed since", self.run_unscreened("pass"))
        self.assertEqual(self.logged("review_verdict"), [])


class RedispatchTest(IdentityTest):
    """Scenario 7: a crashed reviewer is replaced; only the new session records."""

    def test_the_new_session_records_and_a_late_verdict_from_the_old_one_is_refused(self):
        first, worktree = self.dispatch_role("review")
        old = self.task(first)["expected_session"]
        self.starts_up(worktree, old)
        self.body(worktree)
        self.assertIsNone(self.screen("suede verdict pass --pr 7 --body-file verdict.md", worktree, old))
        with mock.patch.object(cli.time, "time", return_value=time.time() + 300):
            second, _ = self.dispatch_role("review")
        new = self.task(second)["expected_session"]
        self.starts_up(worktree, new)
        self.assertEqual(self.task(second)["session"], new)

        reason = self.screen("suede verdict pass --pr 7 --body-file verdict.md", worktree, old)
        self.assertIn("only the session `suede dispatch` bound to review-list records its verdict", reason)
        with mock.patch.object(cli, "must", return_value=""), mock.patch.object(os, "getcwd", return_value=worktree), \
                self.assertRaises(SystemExit) as stopped:
            output_of(cli.cmd_verdict, types.SimpleNamespace(result="pass", pr=7, repo=None, raised=False,
                                                             body_file=os.path.join(worktree, "verdict.md")))
        self.assertIn("issued no unused attestation for task `%s`" % second, str(stopped.exception))
        self.assertEqual(self.logged("review_verdict"), [])

        self.assertIsNone(self.screen("suede verdict pass --pr 7 --body-file verdict.md", worktree, new))
        with mock.patch.object(cli, "must", return_value=""), mock.patch.object(os, "getcwd", return_value=worktree):
            output_of(cli.cmd_verdict, types.SimpleNamespace(result="pass", pr=7, repo=None, raised=False,
                                                             body_file=os.path.join(worktree, "verdict.md")))
        (event,) = self.logged("review_verdict")
        self.assertEqual(event["session"], new)


    def test_an_attestation_of_the_replaced_session_does_not_record_for_the_task(self):
        """Two dispatches in the same second share a task id, so the session is checked as well as the task."""
        with self.assertRaises(LookupError) as refused:
            attestation.issue("old", "demo-list-1", 7, "pass", False, "0" * 64)
            attestation.use("demo-list-1", "new", 7, "pass", False, "0" * 64)
        self.assertIn("it was issued to session old, and the task is now bound to new", str(refused.exception))


class PassBeforeAttestationTest(IdentityTest):
    """Scenario 8: a pass posted and logged before verdicts were attested."""

    def logged_before(self, kind, result="pass"):
        lib.log_event(kind, result=result, url=self.pr["url"], project="demo", task="list", sha=self.head(),
                      raised=False if kind == "review_verdict" else None, text_hash="0" * 64)

    def test_automerge_asks_for_a_fresh_review(self):
        self.pr["comments"].append(verdict("pass", self.head()))
        self.logged_before("review_verdict")
        self.assert_refused("the review pass posted on %s has no guard attestation in the ledger" % self.head()[:8])

    def test_suede_merge_asks_for_a_fresh_review_and_test_at_every_tier(self):
        self.pr["comments"].append(verdict("pass", self.head()))
        self.logged_before("review_verdict")
        for tier in ("R2", "R1", "R0"):
            merged, shown = self.merge(tier=tier)
            self.assertFalse(merged)
            self.assertIn("dispatch a fresh review", shown)
        self.attested(verdict("pass", self.head()))
        self.pr["comments"].append({"body": "<!-- suede-test: pass %s -->\n**Pass**: drove it.\n" % self.head()})
        self.logged_before("test_verdict")
        merged, shown = self.merge(tier="R0")
        self.assertFalse(merged)
        self.assertIn("the hands-on test pass posted on %s has no guard attestation" % self.head()[:8], shown)
        self.assertIn("dispatch a fresh hands-on test", shown)


class StoreFailureTest(IdentityTest):
    """Scenario 9."""

    def test_a_store_the_guard_cannot_write_refuses_with_the_reason(self):
        reviewer = self.session("review-list")
        self.starts_up(reviewer, self.session_id(reviewer))
        self.body(reviewer)
        with mock.patch.object(attestation, "issue", side_effect=PermissionError(13, "Permission denied")):
            reason = self.screen("suede verdict pass --pr 7 --body-file verdict.md", reviewer,
                                 self.session_id(reviewer))
        self.assertIn("could not write the attestation `suede verdict` needs, so it would record nothing", reason)
        self.assertIn("Permission denied", reason)

    def test_a_missing_store_refuses_the_verdict_and_says_why(self):
        self.assertFalse(os.path.exists(os.path.join(lib.STATE_DIR, attestation.FOLDER)))
        reviewer = self.session("review-list")
        refusal = self.refused_verdict("pass", cwd=reviewer, command="bash v.sh")
        self.assert_nothing_recorded(refusal, "the Suede guard issued no unused attestation for task")
        self.assertIn("good for 60 seconds and one use", refusal)

    def test_an_unreadable_store_refuses_the_verdict(self):
        reviewer = self.session("review-list")
        with mock.patch.object(attestation.os, "listdir", side_effect=PermissionError(13, "Permission denied")):
            refusal = self.refused_verdict("pass", cwd=reviewer)
        self.assert_nothing_recorded(refusal, "Permission denied")


class HandsOnTestTest(IdentityTest):
    """Scenario 10."""
    tier = "R0"

    def test_suede_merge_needs_the_testers_attested_pass(self):
        self.passed_review(self.head())
        task_id, tester = self.dispatch_role("test", tier="R0")
        self.starts_up(tester, self.task(task_id)["expected_session"])
        self.pr["comments"].append({"body": "<!-- suede-test: pass %s -->\n**Pass**: drove it.\n" % self.head()})
        merged, shown = self.merge(tier="R0")
        self.assertFalse(merged)
        self.assertIn("dispatch a fresh hands-on test", shown)
        self.pr["comments"].pop()
        self.verdict("pass", cwd=tester)
        (event,) = self.logged("test_verdict")
        self.assertEqual(event["session"], self.task(task_id)["expected_session"])
        merged, shown = self.merge(tier="R0")
        self.assertTrue(merged, shown)

    def test_a_tester_pass_from_another_session_is_refused(self):
        self.attested(verdict("pass", self.head()))
        task_id, tester = self.dispatch_role("test", tier="R0")
        self.starts_up(tester, self.task(task_id)["expected_session"])
        refusal = self.refused_verdict("pass", cwd=tester, caller=self.worktree,
                                       command="cd %s && suede verdict pass --pr 7 --body-file v.md" % tester)
        self.assertIn("issued no unused attestation for task `%s`" % task_id, refusal)
        self.assertEqual(len(self.pr["comments"]), 1)
        self.assertEqual(self.logged("test_verdict"), [])


class OtherReviewWorktreeTest(IdentityTest):
    """Scenarios 11 and 12: a reviewer of task Y reaches into review-X by a `cd` the guard does not follow."""

    def test_pushd_and_a_variable_cd_into_another_review_worktree_are_refused(self):
        theirs, mine = self.session("review-list"), self.session("review-export")
        self.starts_up(theirs, self.session_id(theirs))
        for command in ["pushd %s && suede verdict pass --pr 7 --body-file v.md" % theirs,
                        "D=%s; cd $D && suede verdict pass --pr 7 --body-file v.md" % theirs]:
            refusal = self.refused_verdict("pass", cwd=theirs, caller=mine, command=command)
            self.assert_nothing_recorded(refusal, "issued no unused attestation for task `demo-list-review`")


class PlainVerdictTest(IdentityTest):
    def test_only_a_single_plain_suede_verdict_is_read_as_one(self):
        plain = ["suede verdict pass --pr 7 --body-file v.md",
                 "/usr/local/suede/bin/suede verdict fail --pr 7 --body-file v.md --raise",
                 "suede verdict pass --pr=7 --body-file=v.md --re .",
                 "suede verdict pass --pr 7 --body v.md"]
        not_plain = ["cd . && suede verdict pass --pr 7 --body-file v.md",
                     "suede verdict pass --pr 7 --body-file $F",
                     "suede verdict pass --pr 7 --body-file `ls`",
                     "suede verdict pass --pr 7 --body-file v.md\nrm -rf x",
                     "SUEDE_STATE_DIR=/tmp/x suede verdict pass --pr 7 --body-file v.md",
                     "env suede verdict pass --pr 7 --body-file v.md",
                     "python3 ./bin/suede verdict pass --pr 7 --body-file v.md",
                     "suede verdict pass --pr 7 --body-file v.md > out",
                     "suede verdict pass --pr seven --body-file v.md",
                     "suede results --pr 7"]
        for command in plain:
            self.assertIsNotNone(guard.plain_verdict(command), command)
        for command in not_plain:
            self.assertIsNone(guard.plain_verdict(command), command)

    def test_a_plain_verdict_from_a_review_worktree_nobody_dispatched_is_refused(self):
        stray = self.session("review-stray", dispatched=False)
        reason = self.screen("suede verdict pass --pr 7 --body-file v.md", stray, "someone")
        self.assertIn("no `suede dispatch` of review-stray is recorded", reason)

    def test_attestations_live_apart_from_the_ledger(self):
        reviewer = self.session("review-list")
        self.starts_up(reviewer, self.session_id(reviewer))
        self.body(reviewer)
        self.screen("suede verdict pass --pr 7 --body-file verdict.md", reviewer, self.session_id(reviewer))
        (name,) = os.listdir(os.path.join(lib.STATE_DIR, attestation.FOLDER))
        with open(lib.state_path("ledger", "events.jsonl")) as handle:
            self.assertNotIn(name.split(".")[0], handle.read())


class BodyFileLocationTest(IdentityTest):
    """Scenarios 13 and 14: the body file lives in the recording session's own worktree, where no other task's session
    can write, and not in `$TMPDIR`, which every sandboxed session shares."""

    def setUp(self):
        super().setUp()
        self.reviewer = self.session("review-list")
        self.starts_up(self.reviewer, self.session_id(self.reviewer))

    def shared_temp_file(self):
        handle, path = tempfile.mkstemp(suffix=".md")
        os.write(handle, b"**Pass**: reviewed.\n")
        os.close(handle)
        self.addCleanup(os.unlink, path)
        return path

    def recorded_from(self, body_file):
        """Runs `suede verdict pass --pr 7 --body-file <body_file>` from the reviewer's worktree, with the attestation
        the guard issues for that plain spelling."""
        self.screen("suede verdict pass --pr 7 --body-file %s" % body_file, self.reviewer, self.session_id(self.reviewer))
        posted = []
        with mock.patch.object(cli, "must", side_effect=lambda cmd, cwd=None: posted.append(cmd) or ""), \
                mock.patch.object(os, "getcwd", return_value=self.reviewer), self.assertRaises(SystemExit) as stopped:
            output_of(cli.cmd_verdict, types.SimpleNamespace(result="pass", pr=7, body_file=body_file, repo=None,
                                                             raised=False))
        self.assertEqual(posted, [])
        return str(stopped.exception)

    def assert_refused_for_its_location(self, body_file):
        refusal = self.recorded_from(body_file)
        self.assert_nothing_recorded(refusal, "the verdict body file must be inside this session's own worktree, %s"
                                     % self.reviewer)
        self.assertIn(os.path.realpath(body_file) if os.path.islink(body_file) else body_file, refusal)

    def test_a_body_file_in_the_shared_temp_directory_is_refused_and_told_where_to_go(self):
        self.assert_refused_for_its_location(self.shared_temp_file())

    def test_a_link_in_the_worktree_to_the_shared_temp_directory_is_refused(self):
        link = os.path.join(self.reviewer, "verdict-7.md")
        os.symlink(self.shared_temp_file(), link)
        self.assert_refused_for_its_location(link)

    def test_a_link_in_the_worktree_to_another_worktree_is_refused(self):
        theirs = self.body(self.worktree, "**Pass**: written by the builder.\n")
        link = os.path.join(self.reviewer, "verdict-7.md")
        os.symlink(theirs, link)
        self.assert_refused_for_its_location(link)

    def test_a_body_file_in_a_folder_of_the_worktree_records(self):
        folder = os.path.join(self.reviewer, "notes")
        os.makedirs(folder)
        body = self.body(folder)
        self.screen("suede verdict pass --pr 7 --body-file notes/verdict.md", self.reviewer,
                    self.session_id(self.reviewer))
        with mock.patch.object(cli, "must", return_value=""), mock.patch.object(os, "getcwd", return_value=self.reviewer):
            output_of(cli.cmd_verdict, types.SimpleNamespace(result="pass", pr=7, body_file=body, repo=None,
                                                             raised=False))
        self.assertEqual(len(self.logged("review_verdict")), 1)
