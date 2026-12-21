import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from suede import cli
from tests import fake_github
from tests.test_increments import git, output_of

ISSUE_URL = "https://github.com/o/demo/issues/%d"
PULL_URL = "https://github.com/o/demo/pull/%d"
FAKE_GH = """#!/bin/sh
echo "$*" >> "$GH_DIR/calls"
key="$1-$2-$3"
if [ -f "$GH_DIR/$key.err" ]; then cat "$GH_DIR/$key.err" >&2; exit 1; fi
if [ -f "$GH_DIR/$key.json" ]; then cat "$GH_DIR/$key.json"; exit 0; fi
if [ "$2" = view ]; then echo "GraphQL: Could not resolve to an issue or pull request with the number of $3." >&2; exit 1; fi
"""


class IssueCloseTest(unittest.TestCase):
    """A scratch repository whose `gh` on PATH serves `issue view <n>` and `pr view <n>` from files and records every
    call. Issue #60 is open, PR #61 is merged."""

    def setUp(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base)
        self.repo = os.path.join(base, "demo")
        git(base, "init", "-q", "-b", "main", self.repo)
        self.gh_dir = os.path.join(base, "gh")
        tools = os.path.join(base, "bin")
        os.makedirs(self.gh_dir)
        os.makedirs(tools)
        with open(os.path.join(tools, "gh"), "w") as handle:
            handle.write(FAKE_GH)
        os.chmod(os.path.join(tools, "gh"), 0o755)
        env = mock.patch.dict(os.environ, {"PATH": tools + os.pathsep + os.environ["PATH"], "GH_DIR": self.gh_dir})
        env.start()
        self.addCleanup(env.stop)
        self.an_issue(60)
        self.a_pr(61, "MERGED")

    def serve(self, key, value):
        with open(os.path.join(self.gh_dir, key + ".json"), "w") as handle:
            json.dump(value, handle)

    def an_issue(self, number, state="OPEN"):
        self.serve("issue-view-%d" % number, {"number": number, "title": "Dark mode", "state": state,
                                              "url": ISSUE_URL % number})

    def a_pr(self, number, state):
        self.serve("issue-view-%d" % number, {"number": number, "title": "Dark mode", "url": PULL_URL % number,
                                              "state": "CLOSED" if state == "MERGED" else state})
        self.serve("pr-view-%d" % number, dict(fake_github.PULL_REQUEST, number=number, state=state,
                                               url=PULL_URL % number))

    def refuse(self, key, stderr):
        with open(os.path.join(self.gh_dir, key + ".err"), "w") as handle:
            handle.write(stderr)

    def close(self, issue=60, fixed_by=None, duplicate_of=None, cwd=None):
        args = types.SimpleNamespace(issue=issue, fixed_by=fixed_by, duplicate_of=duplicate_of, repo=self.repo,
                                     project=None)
        with mock.patch.object(os, "getcwd", return_value=cwd or self.repo):
            return output_of(cli.cmd_issue_close, args)

    def failure(self, **kwargs):
        with self.assertRaises(SystemExit) as stopped:
            self.close(**kwargs)
        return str(stopped.exception.code)

    def calls(self):
        path = os.path.join(self.gh_dir, "calls")
        if not os.path.exists(path):
            return []
        with open(path) as handle:
            return handle.read().splitlines()

    def writes(self):
        return [call for call in self.calls() if call.split()[1] not in ("view",)]


class FixedByTest(IssueCloseTest):
    def test_an_issue_whose_merged_pr_said_only_its_number_is_closed_as_completed_linking_the_pr(self):
        shown = self.close(fixed_by=61)
        self.assertEqual(self.writes(), ["issue close 60 --reason completed --comment Fixed by #61."])
        self.assertEqual(shown, "closed #60 as completed, fixed by #61: %s\n" % ISSUE_URL % 60)

    def test_an_issue_someone_already_closed_is_refused_with_no_comment(self):
        self.an_issue(60, state="CLOSED")
        self.assertEqual(self.failure(fixed_by=61), "suede: issue #60 is already closed; nothing changed")
        self.assertEqual(self.writes(), [])

    def test_a_pr_still_open_or_closed_without_merging_leaves_the_issue_open(self):
        for state, said in (("OPEN", "open"), ("CLOSED", "closed without merging")):
            self.a_pr(61, state)
            self.assertEqual(self.failure(fixed_by=61),
                             "suede: PR #61 is %s, not merged; issue #60 stays open" % said)
        self.assertEqual(self.writes(), [])

    def test_a_pr_number_that_does_not_exist_here_is_refused_with_gh_reason(self):
        self.assertEqual(self.failure(fixed_by=999),
                         "suede: issue #60 not closed: GraphQL: Could not resolve to an issue or pull request with "
                         "the number of 999.")
        self.assertEqual(self.writes(), [])

    def test_a_fixed_by_number_that_is_an_issue_is_refused(self):
        self.an_issue(58)
        self.assertEqual(self.failure(fixed_by=58),
                         "suede: #58 is an issue, not a pull request; issue #60 stays open")
        self.assertEqual(self.writes(), [])


class DuplicateOfTest(IssueCloseTest):
    def test_a_new_finding_matching_an_older_issue_is_closed_as_its_duplicate(self):
        self.an_issue(12)
        self.an_issue(9, state="CLOSED")
        shown = self.close(issue=12, duplicate_of=9)
        self.assertEqual(self.writes(), ["issue close 12 --duplicate-of 9 --comment Duplicate of #9."])
        self.assertEqual(shown, "closed #12 as a duplicate of #9: %s\n" % ISSUE_URL % 12)

    def test_an_issue_named_as_its_own_duplicate_is_refused_before_github(self):
        self.assertEqual(self.failure(issue=60, duplicate_of=60),
                         "suede: issue #60 cannot be a duplicate of itself; nothing changed")
        self.assertEqual(self.calls(), [])

    def test_a_duplicate_of_a_pr_is_refused(self):
        self.assertEqual(self.failure(duplicate_of=61), "suede: #61 is a pull request, not an issue")
        self.assertEqual(self.writes(), [])

    def test_a_duplicate_of_a_missing_issue_is_refused(self):
        self.assertIn("Could not resolve", self.failure(duplicate_of=404))
        self.assertEqual(self.writes(), [])


class RefusedTest(IssueCloseTest):
    def test_a_missing_issue_or_a_pr_number_given_as_the_issue_is_refused(self):
        self.assertIn("Could not resolve", self.failure(issue=404, fixed_by=61))
        self.assertEqual(self.failure(issue=61, fixed_by=61), "suede: #61 is a pull request, not an issue")
        self.assertEqual(self.writes(), [])

    def test_a_builder_or_reviewer_worktree_is_refused(self):
        for name in ("issue-close", "review-issue-close"):
            worktree = os.path.join(self.repo, ".claude", "worktrees", name)
            os.makedirs(worktree)
            self.assertIn("`suede issue-close` is the orchestrator's", self.failure(fixed_by=61, cwd=worktree))
        self.assertEqual(self.calls(), [])

    def test_a_gh_failure_on_the_close_reports_gh_reason_and_no_close(self):
        self.refuse("issue-close-60", "To get started with GitHub CLI, please run:  gh auth login\n")
        self.assertEqual(self.failure(fixed_by=61),
                         "suede: issue #60 not closed: GitHub was not asked: `gh` is not signed in. Run `gh auth login`")


class ParserTest(unittest.TestCase):
    def parse(self, argv):
        return cli.build_parser().parse_args(argv)

    def test_each_kind_of_evidence_parses(self):
        parsed = self.parse(["issue-close", "--project", "demo", "--issue", "60", "--fixed-by", "61"])
        self.assertEqual((parsed.handler, parsed.issue, parsed.fixed_by, parsed.duplicate_of),
                         (cli.cmd_issue_close, 60, 61, None))
        parsed = self.parse(["issue-close", "--issue", "12", "--duplicate-of", "9"])
        self.assertEqual((parsed.fixed_by, parsed.duplicate_of), (None, 9))

    def test_no_evidence_or_both_kinds_is_a_usage_error(self):
        for evidence in ([], ["--fixed-by", "61", "--duplicate-of", "9"]):
            with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as stopped:
                self.parse(["issue-close", "--issue", "60"] + evidence)
            self.assertEqual(stopped.exception.code, 2, evidence)
