import json
import os
import types
from unittest import mock

from suede import cli, host, lib
from tests.test_increments import SESSION, ScratchRepo, git, output_of, verdict

FAKE_REX = '#!/bin/sh\necho "$*" >> "$REX_LOG"\necho "{}"\n'
FAKE_CLAUDE = ('#!/bin/sh\necho "$PWD|$*" | tr "\\n" " " >> "$CLAUDE_LOG"\necho >> "$CLAUDE_LOG"\n'
               'echo "backgrounded · a7ff59d4 · demo · list"\n')


class DispatchStaysOutOfRexTest(ScratchRepo):
    """Workers are never talked to, so no dispatch shows one in the owner's Rex, even with `rex` at hand."""

    def setUp(self):
        super().setUp()
        tools = os.path.dirname(self.claude_log)
        self.rex_log = os.path.join(tools, "rex.log")
        rex_bin = os.path.join(tools, "rexbin")
        os.makedirs(rex_bin)
        with open(os.path.join(rex_bin, "rex"), "w") as handle:
            handle.write(FAKE_REX)
        os.chmod(os.path.join(rex_bin, "rex"), 0o755)
        with open(os.path.join(tools, "bin", "claude"), "w") as handle:
            handle.write(FAKE_CLAUDE)
        env = mock.patch.dict(os.environ, {"PATH": rex_bin + os.pathsep + os.environ["PATH"],
                                           "REX_BIN_DIR": rex_bin, "REX_LOG": self.rex_log})
        env.start()
        self.addCleanup(env.stop)

    def rex_calls(self):
        if not os.path.exists(self.rex_log):
            return []
        with open(self.rex_log) as handle:
            return handle.read().splitlines()

    def run_dispatch(self, **dispatch):
        args = dict(repo=self.repo, task="list", tier="R1", size="M", brief=self.brief, role="build",
                    cloud=False, force=True, final=False, fixes=None, issue=None, fix_round=False)
        args.update(dispatch)
        shown = output_of(cli.cmd_dispatch, types.SimpleNamespace(**args))
        lib.write_state("tasks", {key: dict(value, status="pr_open") for key, value in lib.read_state("tasks").items()})
        return shown

    def assert_out_of_rex(self, shown):
        self.assertNotIn("Rex", shown)
        self.assertEqual(self.rex_calls(), [])

    def test_build_review_fix_round_and_re_review_make_no_rex_call(self):
        with open(lib.state_path("ledger", "events.jsonl"), "w") as events:
            events.write(json.dumps({"ts": 1, "event": "session_start", "session": SESSION,
                                     "task_id": "demo-list-1"}) + "\n")
        self.record("demo-list-1")
        for dispatch in (dict(role="review"), dict(fix_round=True), dict(role="review"), dict(role="review", final=True)):
            self.pr["comments"] = [verdict("fail", "0" * 40)]
            self.assert_out_of_rex(self.run_dispatch(**dispatch))
        self.assertEqual(len([call for call in self.claude_calls() if "--bg" in call]), 4)

    def test_a_first_build_makes_no_rex_call(self):
        shown = self.run_dispatch()
        self.assertTrue(shown.splitlines()[-1].startswith("estimate: about "), shown)
        self.assert_out_of_rex(shown)

    def test_a_hands_on_test_makes_no_rex_call(self):
        self.pr["comments"] = [verdict("pass", git(self.worktree, "rev-parse", "HEAD"))]
        with mock.patch.object(cli, "pr_ready_for_test", return_value=host.PullRequest(7, "#7")):
            self.assert_out_of_rex(self.run_dispatch(role="test", tier="R0"))

    def test_a_cloud_dispatch_makes_no_rex_call(self):
        shown = self.run_dispatch(role="review", cloud=True)
        self.assertIn("--cloud", self.claude_calls()[0])
        self.assert_out_of_rex(shown)
