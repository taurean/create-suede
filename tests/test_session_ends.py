"""When Suede ends a worker's session, and which ones it never touches."""
import json
import os
import subprocess
import time
import unittest
from unittest import mock

from suede import agents, lib
from tests.mac import Mac, git
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_idle_worker import IdleWorkerBase, assistant, background, text
from tests.test_increments import SESSION, ScratchRepo, verdict

COPY = "22222222-2222-4333-8444-555555555555"
OTHER = "33333333-2222-4333-8444-555555555555"


class FakeClaude:
    """The `claude` command. As the real one does, it starts a copy when it is told to resume a session that is open,
    and lists no session that was stopped. `starts` has each start, with the sessions that were open just before."""

    def __init__(self, run):
        self.run, self.open, self.starts, self.stopped = run, [], [], []
        self.lists = self.stops = True

    def has_open(self, session_id, cwd, kind="background"):
        entry = {"sessionId": session_id, "cwd": cwd, "kind": kind}
        self.open.append(dict(entry, id=session_id[:8]) if kind == "background" else entry)

    def ids(self):
        return [entry["sessionId"] for entry in self.open]

    def __call__(self, command, *args, **kwargs):
        if command[0] != "claude":
            return self.run(command, *args, **kwargs)
        if command[1] == "agents":
            return (0, json.dumps(self.open)) if self.lists else (1, "the background service is not running\n")
        if command[1] == "stop":
            self.stopped.append(command[2])
            if self.stops:
                self.open = [entry for entry in self.open if entry.get("id") != command[2]]
            return 0, ""
        self.starts.append((command, self.ids()))
        wanted = command[command.index("--resume") + 1] if "--resume" in command else None
        started = wanted if wanted and wanted not in self.ids() else "%08d-0000-4000-8000-000000000000" % len(self.starts)
        self.has_open(started, kwargs["cwd"])
        return 0, "backgrounded · %s · demo\n" % started[:8]


class OneBuilderTest(ScratchRepo):
    """The task `list` has an open pull request, and the session that built it is still open."""

    def setUp(self):
        super().setUp()
        self.claude = FakeClaude(lib.run)
        run = mock.patch.object(lib, "run", side_effect=self.claude)
        run.start()
        self.addCleanup(run.stop)
        self.record("demo-list-1")
        self.has_open(SESSION, "demo-list-1", self.worktree)
        self.pr["comments"] = [verdict("fail", self.commit_at_head())]

    def commit_at_head(self):
        return self.fake_gh(["pr", "view"])["headRefOid"]

    def has_open(self, session, task_id, cwd, kind="background", source="startup"):
        lib.log_event("session_start", session=session, task_id=task_id, source=source)
        self.claude.has_open(session, cwd, kind)

    def refusal(self):
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch(fix_round=True)
        self.assertEqual(self.claude.starts, [])
        self.assertEqual(list(lib.read_state("tasks")), ["demo-list-1"])
        return str(stopped.exception)

    def test_a_fix_round_goes_on_in_the_builders_own_session_and_starts_no_second(self):
        self.dispatch(fix_round=True)
        ((command, open_before),) = self.claude.starts
        self.assertIn(SESSION, command)
        self.assertEqual(open_before, [])
        self.assertEqual(self.claude.ids(), [SESSION])

    def test_the_next_increment_replaces_the_session_of_the_one_before(self):
        self.dispatch()
        ((command, open_before),) = self.claude.starts
        self.assertIn("--worktree", command)
        self.assertEqual(open_before, [])
        self.assertEqual(len(self.claude.ids()), 1)

    def test_copies_that_earlier_rounds_left_open_end_too(self):
        self.record("demo-list-2", status="continued")
        self.has_open(COPY, "demo-list-2", self.worktree, source="fork")
        self.dispatch(fix_round=True)
        self.assertEqual(self.claude.ids(), [COPY])
        self.assertEqual(sorted(self.claude.stopped), [SESSION[:8], COPY[:8]])

    def test_no_other_session_is_ended(self):
        """Another task's builder, this task's reviewer, a session that no dispatch started, and one that a person
        has open in a terminal."""
        self.record("demo-other-1", task="other")
        self.record("demo-list-review", role="review", status="reviewed")
        others = [name * 8 + OTHER[8:] for name in "abcd"]
        self.has_open(others[0], "demo-other-1", self.repo)
        self.has_open(others[1], "demo-list-review", self.repo)
        self.claude.has_open(others[2], self.worktree)
        self.has_open(others[3], "demo-list-1", self.worktree, kind="interactive")
        lib.log_event("session_start", session=SESSION, task_id="demo-list-1", source="resume")
        self.dispatch(fix_round=True)
        self.assertEqual(self.claude.stopped, [SESSION[:8]])
        self.assertEqual(self.claude.ids(), others + [SESSION])

    def test_a_builder_that_does_not_end_keeps_a_second_from_starting(self):
        self.claude.stops = False
        with mock.patch.object(agents, "ENDING_SECONDS", 0):
            said = self.refusal()
        self.assertIn("no session started", said)
        self.assertIn("claude stop " + SESSION[:8], said)

    def test_nothing_starts_when_claude_does_not_say_which_sessions_are_open(self):
        self.claude.lists = False
        self.assertIn("the background service is not running", self.refusal())


class VerdictTest(IdleWorkerBase):
    """A reviewer's session and a tester's, whose own Stop hook ends them."""

    def setUp(self):
        super().setUp()
        folder = os.path.join(self.repo, ".claude", "stand-in")
        self.stopped = os.path.join(folder, "stopped")
        os.makedirs(folder)
        with open(os.path.join(folder, "claude"), "w") as handle:
            handle.write("#!/bin/sh\ncase $1 in\n  agents) echo '%s' ;;\n  stop) echo $2 > '%s' ;;\nesac\n" % (
                json.dumps([{"sessionId": SESSION, "id": SESSION[:8], "kind": "background"}]), self.stopped))
        os.chmod(os.path.join(folder, "claude"), 0o755)
        environment = mock.patch.dict(os.environ, {"PATH": folder + os.pathsep + os.environ["PATH"]})
        environment.start()
        self.addCleanup(environment.stop)
        self.write_transcript([assistant(10, text("Recorded a fail."))])

    def judged(self, role="review", status="reviewed", session=SESSION, **fields):
        self.on_branch("add-list", {"review": "review", "test": "tester"}[role])
        self.dispatched("demo-add-list-" + role, role=role, status=status, session=session, **fields)

    def ends(self, within=5.0):
        """Whether `claude stop` was run, which the hook leaves behind it."""
        self.assertEqual(self.stop(session_id=SESSION), 0)
        deadline = time.time() + within
        while not os.path.exists(self.stopped) and time.time() < deadline:
            time.sleep(0.01)
        return os.path.exists(self.stopped)

    def test_a_reviewer_ends_with_the_turn_that_recorded_its_verdict(self):
        self.judged()
        self.assertTrue(self.ends())
        with open(self.stopped) as handle:
            self.assertEqual(handle.read().strip(), SESSION[:8])

    def test_so_does_a_tester(self):
        self.judged("test", "tested")
        self.assertTrue(self.ends())

    def test_one_without_a_verdict_goes_on(self):
        self.judged(status="running")
        self.assertFalse(self.ends(within=0.1))

    def test_one_goes_on_while_a_command_of_its_own_still_runs(self):
        self.judged()
        self.append([assistant(5, background("tool-1"))])
        self.assertFalse(self.ends(within=0.1))

    def test_a_session_that_a_person_opened_in_the_reviewers_worktree_goes_on(self):
        self.judged(session="the-reviewers-own")
        self.assertFalse(self.ends(within=0.1))


class MergedTest(Mac):
    """A builder's session ends when its pull request has merged, so that its worktree can go."""

    def setUp(self):
        super().setUp()
        head = git(self.task, "rev-parse", "HEAD")
        self.number = self.open_pr(body=GOOD_BODY, comments=[verdict("pass", head)])
        url = "https://github.com/someone/pantry/pull/%d" % self.number
        lib.log_event("review_verdict", result="pass", sha=head, url=url, attestation="attested")
        self.record(status="pr_open", pr_id=self.number, pr_url=url)
        (self.key,) = lib.read_state("tasks")
        lib.log_event("session_start", session=SESSION, task_id=self.key, source="startup")
        self.sessions = [{"sessionId": SESSION, "id": SESSION[:8], "cwd": self.task}]

    def program(self, run):
        def run_or_claude(command, *args, **kwargs):
            if isinstance(command, list) and command[:2] == ["claude", "stop"]:
                self.sessions = [each for each in self.sessions if each["id"] != command[2]]
                return subprocess.CompletedProcess(command, 0, "", "")
            return on_the_mac(command, *args, **kwargs)
        on_the_mac = super().program(run)
        return run_or_claude

    def test_by_suede_merge_which_then_removes_the_worktree(self):
        said, code = self.suede("merge", "--pr", str(self.number))
        self.assertEqual(code, 0, said)
        self.assertEqual(self.sessions, [])
        self.assertIn("Removed the worktree", said)

    def test_on_the_hosts_page_once_status_finds_it_out(self):
        self.suede("status")
        self.assertEqual(len(self.sessions), 1)
        self.merge_on_github(self.number)
        self.suede("status")
        self.assertEqual(self.sessions, [])


if __name__ == "__main__":
    unittest.main()
