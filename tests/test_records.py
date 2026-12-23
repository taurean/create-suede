"""The ids that the state folder and the ledger keep, and records from before they kept any."""
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from suede import cli, lib
from tests import fake_github
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_increments import PR_URL, output_of
from tests.test_standard_automerge import StandardTest


class RecordTest(StandardTest):
    def newest(self, kind):
        return self.logged(kind)[-1]

    def open_pr(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md") as body, \
                fake_github.says(self.answer, lambda cmd: None), \
                mock.patch.object(os, "getcwd", return_value=self.worktree):
            body.write(GOOD_BODY)
            body.flush()
            output_of(cli.main, ["pr", "--title", "Add list", "--body-file", body.name])


class KeptIdTest(RecordTest):
    def test_each_event_about_a_pr_names_it_by_id_and_as_a_person_reads_it(self):
        self.open_pr()
        self.verdict("pass")
        merged, shown = self.automerge()
        self.assertTrue(merged, shown)
        for kind in ("pr_opened", "review_verdict", "merged"):
            event = self.newest(kind)
            self.assertEqual((event["pr_id"], event["pr_shown"], event["url"]), (7, "#7", PR_URL), kind)
            self.assertEqual(event["task"], "list", kind)
        opened = lib.read_state("tasks")["demo-list-1"]
        self.assertEqual((opened["pr_id"], opened["pr_shown"], opened["pr_url"]), (7, "#7", PR_URL))

    def test_a_dispatch_names_its_issue_and_the_pr_it_repairs(self):
        with fake_github.says():
            output_of(cli.main, ["dispatch", "--repo", self.repo, "--task", "repair", "--tier", "R1", "--size", "S",
                                 "--brief", self.brief, "--issue", "#12", "--fixes", "7"])
        event = self.newest("task_dispatched")
        self.assertEqual((event["issue"], event["issue_shown"], event["fixes"], event["fixes_shown"]),
                         (12, "#12", 7, "#7"))

    def test_an_id_that_is_none_is_refused(self):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as stopped:
            cli.main(["results", "--repo", self.repo, "--pr", "list"])
        self.assertEqual(stopped.exception.code, 2)


class EarlierRecordTest(RecordTest):
    """The same goal, once as 0.14 recorded it and once with ids and the task of the merge."""

    def shown(self, with_ids):
        slug, merged = dict(project="demo", task="list"), dict(project="demo", **({"task": "list"} if with_ids else {}))
        named = {"pr_id": 7, "pr_shown": "#7"} if with_ids else {}
        path = lib.state_path("ledger", "events.jsonl")
        with open(path, "w") as handle:
            for minute, kind, fields in (
                    (0, "task_dispatched", dict(slug, role="build", tier="R1", size="S", task_id="a")),
                    (5, "pr_opened", dict(slug, tier="R1", url=PR_URL, **named)),
                    (9, "review_verdict", dict(slug, result="pass", url=PR_URL, findings=0, notes=1, **named)),
                    (12, "merged", dict(merged, tier="R1", url=PR_URL, automatic=True, **named)),
                    (20, "task_dispatched", dict(project="demo", task="repair", role="build", tier="R1", size="S",
                                                 task_id="b", fixes=7, **({"fixes_shown": "#7"} if with_ids else {})))):
                handle.write(json.dumps(dict(fields, event=kind, ts=1797000000 + minute * 60)) + "\n")
        before = open(path).read()
        shown = output_of(cli.cmd_ledger, types.SimpleNamespace(days=3650))
        self.assertEqual(open(path).read(), before)
        return shown

    def test_the_ledger_shows_the_same_and_rewrites_nothing(self):
        shown = self.shown(with_ids=False)
        self.assertIn("demo · list · R1 · #7", shown)
        self.assertIn("follow-ups 1", shown)
        self.assertEqual(shown, self.shown(with_ids=True))


if __name__ == "__main__":
    unittest.main()
