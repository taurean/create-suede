import os
import tempfile
import types
from unittest import mock

from suede import cli
from tests.test_increments import PR_URL, ScratchRepo, output_of

MARKER = "\n<!-- suede: tier=R1 task=list -->\n"


def body_with(what, verified="42 passed, 0 failed.", extra_lines=0):
    return ("## What\n%s\n\n## Ask\nNone\n\n## Verified\n%s\n%s\n<details><summary>Agent context</summary>\n\n"
            "Chose a file over a flag.\n\n</details>\n"
            % (what, verified, "".join("- line %d\n" % n for n in range(extra_lines))))


class ClosingKeywordTest(ScratchRepo):
    """`suede pr` for task `list`, whose build records may name the GitHub issue it was dispatched for."""

    def open_pr(self, body):
        """Runs `suede pr` from the worktree; returns the body it published."""
        bodies = []

        def must(cmd, **_):
            if "--body-file" in cmd:
                bodies.append(open(cmd[cmd.index("--body-file") + 1]).read())
            return ""

        with tempfile.NamedTemporaryFile("w", suffix=".md") as handle, \
                mock.patch.object(cli, "must", side_effect=must), \
                mock.patch.object(cli, "gh_json", return_value={"number": 7, "url": PR_URL, "isDraft": False}), \
                mock.patch.object(os, "getcwd", return_value=self.worktree):
            handle.write(body)
            handle.flush()
            output_of(cli.cmd_pr, types.SimpleNamespace(title="Add list", body_file=handle.name, tier=None,
                                                        draft=False))
        return bodies[0]

    def refused(self, body):
        with self.assertRaises(SystemExit) as stopped:
            self.open_pr(body)
        return str(stopped.exception.code)

    def test_a_what_that_names_the_issue_only_in_parentheses_gets_closes_as_its_last_line(self):
        self.record("demo-list-1", issue=60)
        published = self.open_pr(body_with("Shows the list in dark mode (#60).\nKeeps the sort order."))
        self.assertEqual(published, body_with("Shows the list in dark mode (#60).\nKeeps the sort order.\nCloses #60")
                         .rstrip() + "\n" + MARKER)

    def test_a_closing_keyword_the_builder_wrote_is_left_as_the_only_one(self):
        self.record("demo-list-1", issue=60)
        for what in ("Fixes #60: the list shows in dark mode.", "Shows the list. RESOLVED #60",
                     "Shows the list.\ncloses #60"):
            self.assertEqual(self.open_pr(body_with(what)), body_with(what).rstrip() + "\n" + MARKER, what)

    def test_another_issue_or_a_longer_number_does_not_count_as_closing_it(self):
        self.record("demo-list-1", issue=60)
        published = self.open_pr(body_with("Shows the list; see #58. Closes #600."))
        self.assertIn("Closes #600.\nCloses #60\n\n## Ask", published)

    def test_a_keyword_outside_what_still_gets_one_in_what(self):
        self.record("demo-list-1", issue=60)
        published = self.open_pr(body_with("Shows the list.", verified="Fixes #60 on a phone."))
        self.assertIn("Shows the list.\nCloses #60\n\n## Ask", published)

    def test_a_later_increment_dispatched_without_the_issue_still_closes_it(self):
        self.record("demo-list-1", issue=60, status="continued")
        self.record("demo-list-2", status="running")
        self.assertIn("Shows more.\nCloses #60\n\n## Ask", self.open_pr(body_with("Shows more.")))

    def test_a_task_with_no_issue_publishes_the_body_unchanged(self):
        self.record("demo-list-1")
        self.assertEqual(self.open_pr(body_with("Shows the list (#60).")),
                         body_with("Shows the list (#60).").rstrip() + "\n" + MARKER)

    def test_a_body_at_the_visible_line_limit_is_refused_once_the_line_is_added(self):
        self.record("demo-list-1", issue=60)
        self.assertIn("Closes #60", self.open_pr(body_with("Shows the list.", extra_lines=18)))
        self.assertIn("26 visible lines; the limit is 25", self.refused(body_with("Shows the list.", extra_lines=19)))

    def test_a_body_without_what_is_still_refused_by_the_format_check(self):
        self.record("demo-list-1", issue=60)
        self.assertIn("visible sections must be exactly", self.refused(body_with("x").replace("## What", "## Summary")))
