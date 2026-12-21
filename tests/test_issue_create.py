import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from suede import cli
from tests.test_increments import git, output_of
from tests.test_issues import URL, issue

FAKE_GH = """#!/bin/sh
printf '%s\\n' "$@" > "$GH_DIR/args-$1-$2"
echo "$*" >> "$GH_DIR/calls"
while [ $# -gt 0 ]; do
  if [ "$1" = --body-file ]; then cp "$2" "$GH_DIR/sent-body"; fi
  shift
done
key=$(tail -1 "$GH_DIR/calls" | cut -d' ' -f1-2 | tr ' ' -)
if [ -f "$GH_DIR/$key.err" ]; then cat "$GH_DIR/$key.err" >&2; exit 1; fi
cat "$GH_DIR/$key.out"
"""


class IssueCreateTest(unittest.TestCase):
    """A scratch repository whose `gh` on PATH serves `issue list` and `issue create` from files
    and keeps a copy of the body file it was handed."""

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
        self.serve("issue-list", json.dumps([]))
        self.serve("issue-create", URL % 12 + "\n")
        self.body = self.write_body("The contrast is too low in dark mode.\n")

    def serve(self, key, text):
        with open(os.path.join(self.gh_dir, key + ".out"), "w") as handle:
            handle.write(text)

    def refuse(self, key, stderr):
        with open(os.path.join(self.gh_dir, key + ".err"), "w") as handle:
            handle.write(stderr)

    def write_body(self, text, name="body.md"):
        path = os.path.join(os.path.dirname(self.repo), name)
        with open(path, "wb") as handle:
            handle.write(text.encode())
        return path

    def create(self, title="Dark-mode contrast", body="default", labels=None, duplicate_ok=False,
               repo="default", cwd=None):
        args = types.SimpleNamespace(title=title, body_file=self.body if body == "default" else body,
                                     label=labels, duplicate_ok=duplicate_ok,
                                     repo=self.repo if repo == "default" else repo)
        with mock.patch.object(os, "getcwd", return_value=cwd or self.repo):
            return output_of(cli.cmd_issue_create, args)

    def failure(self, **kwargs):
        with self.assertRaises(SystemExit) as stopped:
            self.create(**kwargs)
        return str(stopped.exception.code)

    def calls(self):
        path = os.path.join(self.gh_dir, "calls")
        if not os.path.exists(path):
            return []
        with open(path) as handle:
            return handle.read().splitlines()

    def created(self):
        return [call for call in self.calls() if call.startswith("issue create")]

    def create_args(self):
        with open(os.path.join(self.gh_dir, "args-issue-create")) as handle:
            return handle.read().splitlines()

    def sent_body(self):
        with open(os.path.join(self.gh_dir, "sent-body"), "rb") as handle:
            return handle.read()


class FilingTest(IssueCreateTest):
    def test_a_bug_with_a_label_is_filed_and_its_number_and_url_printed_on_one_line(self):
        shown = self.create(labels=["bug"])
        self.assertEqual(shown, "#12 https://github.com/o/demo/issues/12\n")
        sent = self.create_args()
        self.assertEqual(sent[sent.index("--title") + 1], "Dark-mode contrast")
        self.assertEqual(sent[sent.index("--label") + 1], "bug")
        self.assertEqual(self.sent_body(), b"The contrast is too low in dark mode.\n")

    def test_each_label_given_is_applied(self):
        self.create(labels=["bug", "ui"])
        sent = self.create_args()
        self.assertEqual([sent[i + 1] for i, arg in enumerate(sent) if arg == "--label"], ["bug", "ui"])

    def test_two_findings_filed_one_after_another_are_two_issues(self):
        self.create(title="Unused helper in lib")
        self.serve("issue-list", json.dumps([issue(12, "Unused helper in lib")]))
        self.serve("issue-create", URL % 13 + "\n")
        self.assertEqual(self.create(title="Duplicate constant in gate"), "#13 https://github.com/o/demo/issues/13\n")
        self.assertEqual(len(self.created()), 2)

    def test_a_body_with_markdown_quotes_backticks_and_dollars_arrives_byte_for_byte(self):
        text = ("## Steps\n\n```sh\necho \"$HOME\" '$PATH' `whoami` $(date)\n```\n\n"
                "> quoted \\n not a newline\n- [ ] it's \"done\" — naïve ✓\n\n\n")
        self.body = self.write_body(text)
        self.create()
        self.assertEqual(self.sent_body(), text.encode())

    def test_the_body_is_handed_to_gh_as_a_file_never_as_an_argument(self):
        self.create()
        sent = self.create_args()
        self.assertIn("--body-file", sent)
        self.assertNotIn("--body", sent)
        self.assertNotIn("The contrast is too low in dark mode.\n", "\n".join(sent))

    def test_a_body_file_given_relative_to_where_the_command_runs_is_found(self):
        self.create(body="body.md", cwd=os.path.dirname(self.repo))
        self.assertEqual(self.sent_body(), b"The contrast is too low in dark mode.\n")

    def test_without_repo_it_files_on_the_current_directory_repository(self):
        inside = os.path.join(self.repo, "src")
        os.makedirs(inside)
        self.assertEqual(self.create(repo=None, cwd=inside), "#12 https://github.com/o/demo/issues/12\n")


class DuplicateTest(IssueCreateTest):
    def test_a_retry_with_the_same_open_title_refuses_and_points_at_the_first_issue(self):
        self.serve("issue-list", json.dumps([issue(3, "Other"), issue(12, "Dark-mode contrast")]))
        self.assertEqual(self.failure(), "suede: an open issue already has this title: #12 "
                                         "https://github.com/o/demo/issues/12; nothing was created "
                                         "(--duplicate-ok files it anyway)")
        self.assertEqual(self.created(), [])

    def test_the_duplicate_check_reads_every_open_issue_not_the_first_page(self):
        self.create()
        listed = self.calls()[0]
        self.assertIn("--state open", listed)
        self.assertGreater(int(listed.split("--limit ")[1].split()[0]), 30)

    def test_a_title_that_only_resembles_an_open_one_is_filed(self):
        self.serve("issue-list", json.dumps([issue(4, "dark-mode contrast"), issue(5, "Dark-mode contrast v2")]))
        self.assertEqual(self.create(), "#12 https://github.com/o/demo/issues/12\n")

    def test_duplicate_ok_files_it_anyway_without_reading_the_list(self):
        self.serve("issue-list", json.dumps([issue(12, "Dark-mode contrast")]))
        self.serve("issue-create", URL % 13 + "\n")
        self.assertEqual(self.create(duplicate_ok=True), "#13 https://github.com/o/demo/issues/13\n")
        self.assertEqual([call.split()[:2] for call in self.calls()], [["issue", "create"]])

    def test_a_failed_duplicate_check_creates_nothing(self):
        self.refuse("issue-list", "the 'o/demo' repository has disabled issues\n")
        self.assertEqual(self.failure(), "suede: issue not created: the 'o/demo' repository has disabled issues")
        self.assertEqual(self.created(), [])


class RefusedBeforeGitHubTest(IssueCreateTest):
    def test_a_builder_or_reviewer_worktree_is_refused(self):
        for name in ("issue-create", "review-issue-create"):
            worktree = os.path.join(self.repo, ".claude", "worktrees", name)
            os.makedirs(worktree)
            message = self.failure(repo=None, cwd=worktree)
            self.assertIn("`suede issue-create` is the orchestrator's", message)
        self.assertEqual(self.calls(), [])

    def test_an_empty_title_fails(self):
        for title in ("", "   "):
            self.assertEqual(self.failure(title=title), "suede: the issue title is empty; nothing was created")
        self.assertEqual(self.calls(), [])

    def test_a_missing_body_file_fails_naming_it(self):
        missing = os.path.join(self.repo, "nope.md")
        self.assertEqual(self.failure(body=missing),
                         "suede: cannot read the body file %s: No such file or directory; nothing was created"
                         % missing)
        self.assertEqual(self.calls(), [])

    def test_a_body_file_that_cannot_be_read_fails(self):
        self.assertIn("cannot read the body file %s: Is a directory" % self.repo, self.failure(body=self.repo))
        self.assertEqual(self.calls(), [])

    def test_an_empty_body_file_fails(self):
        for text in ("", "\n  \n"):
            self.body = self.write_body(text)
            self.assertEqual(self.failure(), "suede: the body file %s is empty; nothing was created" % self.body)
        self.assertEqual(self.calls(), [])


class GhFailureTest(IssueCreateTest):
    def test_a_misspelled_label_fails_with_gh_reason_and_says_nothing_was_created(self):
        self.refuse("issue-create", "could not add label: 'bugg' not found\n")
        self.assertEqual(self.failure(labels=["bugg"]), "suede: issue not created: could not add label: 'bugg' not found")

    def test_issues_turned_off_is_a_one_line_error(self):
        self.refuse("issue-create", "the 'o/demo' repository has disabled issues\n")
        self.assertEqual(self.failure(duplicate_ok=True),
                         "suede: issue not created: the 'o/demo' repository has disabled issues")

    def test_not_authenticated_fails_with_the_first_line_of_gh_reason(self):
        self.refuse("issue-create", "To get started with GitHub CLI, please run:  gh auth login\n"
                                    "Alternatively, populate the GH_TOKEN environment variable.\n")
        self.assertEqual(self.failure(duplicate_ok=True),
                         "suede: issue not created: To get started with GitHub CLI, please run:  gh auth login")

    def test_no_github_remote_fails(self):
        self.refuse("issue-list", "\nno git remotes found\n")
        self.assertEqual(self.failure(), "suede: issue not created: no git remotes found")


class ParserTest(IssueCreateTest):
    def test_the_command_line_parses_repeated_labels_and_duplicate_ok(self):
        parsed = cli.build_parser().parse_args(["issue-create", "--repo", self.repo, "--title", "T", "--body-file",
                                                "b.md", "--label", "bug", "--label", "ui", "--duplicate-ok"])
        self.assertEqual((parsed.handler, parsed.title, parsed.body_file, parsed.label, parsed.duplicate_ok),
                         (cli.cmd_issue_create, "T", "b.md", ["bug", "ui"], True))
        parsed = cli.build_parser().parse_args(["issue-create", "--title", "T", "--body-file", "b.md"])
        self.assertEqual((parsed.repo, parsed.label, parsed.duplicate_ok), (None, None, False))

    def test_title_and_body_file_are_required(self):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["issue-create", "--title", "T"])
