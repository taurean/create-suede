import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from suede import cli
from tests.test_increments import git, output_of

URL = "https://github.com/o/demo/issues/%d"
FAKE_GH = """#!/bin/sh
echo "$*" >> "$GH_DIR/calls"
key="$1-$2"
if [ "$2" = view ]; then key="$key-$3"; fi
if [ -f "$GH_DIR/$key.err" ]; then cat "$GH_DIR/$key.err" >&2; exit 1; fi
if [ -f "$GH_DIR/$key.fail" ]; then exit 1; fi
cat "$GH_DIR/$key.json"
"""


def issue(number, title, state="OPEN", labels=(), milestone=None, body="", comments=()):
    return {"number": number, "title": title, "state": state,
            "labels": [{"name": name, "color": "ededed"} for name in labels],
            "milestone": {"title": milestone, "number": 1} if milestone else None,
            "url": URL % number, "body": body, "author": {"login": "owner"}, "createdAt": "2026-11-01T10:00:00Z",
            "comments": [{"author": {"login": who}, "createdAt": when, "body": text} for who, when, text in comments]}


class IssuesTest(unittest.TestCase):
    """A scratch repository whose `gh` on PATH serves `issue list` and `issue view <n>` from files."""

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

    def serve(self, key, issues):
        with open(os.path.join(self.gh_dir, key + ".json"), "w") as handle:
            json.dump(issues, handle)

    def refuse(self, key, stderr):
        with open(os.path.join(self.gh_dir, key + ".err"), "w") as handle:
            handle.write(stderr)

    def issues(self, number=None, all=False, bodies=False, repo="default", cwd=None):
        args = types.SimpleNamespace(number=number, all=all, bodies=bodies,
                                     repo=self.repo if repo == "default" else repo)
        with mock.patch.object(os, "getcwd", return_value=cwd or self.repo):
            return output_of(cli.cmd_issues, args)

    def failure(self, **kwargs):
        with self.assertRaises(SystemExit) as stopped:
            self.issues(**kwargs)
        return str(stopped.exception.code)

    def calls(self):
        with open(os.path.join(self.gh_dir, "calls")) as handle:
            return handle.read().splitlines()


class IssueListTest(IssuesTest):
    def test_a_backlog_of_seventeen_prints_the_count_then_one_line_each(self):
        backlog = [issue(n, "Task %d" % n) for n in range(17, 0, -1)]
        backlog[0] = issue(17, "Dark mode", labels=("ui", "enhancement"), milestone="v1")
        self.serve("issue-list", backlog)
        shown = self.issues().splitlines()
        self.assertEqual(shown[0], "17 open issues")
        self.assertEqual(shown[1], "#17 Dark mode | labels: ui, enhancement | milestone: v1")
        self.assertEqual(shown[2], "#16 Task 16 | labels: none | milestone: none")
        self.assertEqual(len(shown), 18)

    def test_the_list_asks_gh_for_every_issue_not_its_first_page(self):
        self.serve("issue-list", [issue(n, "Task %d" % n) for n in range(45, 0, -1)])
        shown = self.issues().splitlines()
        self.assertEqual(shown[0], "45 open issues")
        self.assertEqual(len(shown), 46)
        limit = self.calls()[0].split("--limit ")[1].split()[0]
        self.assertGreater(int(limit), 30)

    def test_a_repository_with_no_open_issues_says_so(self):
        self.serve("issue-list", [])
        self.assertEqual(self.issues(), "No open issues.\n")

    def test_all_includes_closed_issues_with_their_state(self):
        self.serve("issue-list", [issue(3, "Export", labels=("data",)), issue(2, "Old bug", state="CLOSED")])
        shown = self.issues(all=True).splitlines()
        self.assertEqual(shown, ["2 issues, open and closed",
                                 "#3 OPEN Export | labels: data | milestone: none",
                                 "#2 CLOSED Old bug | labels: none | milestone: none"])
        self.assertIn("--state all", self.calls()[0])

    def test_all_with_no_issues_at_all_says_so(self):
        self.serve("issue-list", [])
        self.assertEqual(self.issues(all=True), "No issues, open or closed.\n")

    def test_a_single_open_issue_is_counted_in_the_singular(self):
        self.serve("issue-list", [issue(1, "Only one")])
        self.assertEqual(self.issues().splitlines()[0], "1 open issue")


class IssueViewTest(IssuesTest):
    def test_one_issue_prints_in_full_with_every_comment(self):
        self.serve("issue-view-4", issue(
            4, "Sync with Strava", labels=("integration",), milestone="v2", body="Pull runs from Strava.",
            comments=(("owner", "2026-11-02T10:00:00Z", "Start with read-only."),
                      ("owner", "2026-11-03T09:30:00Z", "Changed my mind: drop writes entirely, read-only is the scope."))))
        self.assertEqual(self.issues(number=4),
                         "#4 Sync with Strava\n"
                         "State: OPEN\n"
                         "Labels: integration\n"
                         "Milestone: v2\n"
                         "URL: https://github.com/o/demo/issues/4\n"
                         "\n"
                         "Pull runs from Strava.\n"
                         "\n"
                         "Comment by owner on 2026-11-02T10:00:00Z:\n"
                         "Start with read-only.\n"
                         "\n"
                         "Comment by owner on 2026-11-03T09:30:00Z:\n"
                         "Changed my mind: drop writes entirely, read-only is the scope.\n")
        self.assertTrue(self.calls()[0].startswith("issue view 4 --json "))

    def test_an_issue_with_no_body_or_comments_says_so(self):
        self.serve("issue-view-5", issue(5, "Bare"))
        shown = self.issues(number=5)
        self.assertIn("URL: https://github.com/o/demo/issues/5\n\nNo description.\n\nNo comments.\n", shown)

    def test_markdown_code_fences_and_long_lines_print_unchanged(self):
        long_line = "x" * 500
        body = "## Steps\n\n```python\nprint('a')\n    indented()\n```\n\n- [ ] item\n" + long_line + "\n"
        self.serve("issue-view-6", issue(6, "Raw", body=body))
        shown = self.issues(number=6)
        self.assertIn("\n\n" + body.rstrip("\n") + "\n\n", shown)

    def test_a_pull_request_number_is_refused_by_number(self):
        self.serve("issue-view-12", dict(issue(12, "A PR"), url="https://github.com/o/demo/pull/12"))
        self.assertEqual(self.failure(number=12), "suede: #12 is a pull request, not an issue")

    def test_a_missing_issue_fails_with_gh_reason_naming_the_number(self):
        self.refuse("issue-view-99",
                    "GraphQL: Could not resolve to an issue or pull request with the number of 99. (repository.issue)\n")
        self.assertEqual(self.failure(number=99), "suede: issue #99: GraphQL: Could not resolve to an issue or "
                                                  "pull request with the number of 99. (repository.issue)")

    def test_bodies_prints_every_open_issue_in_the_single_issue_format(self):
        backlog = [issue(n, "Task %d" % n, body="Body of %d" % n,
                         comments=(("owner", "2026-11-0%dT00:00:00Z" % (n % 9 + 1), "Note on %d" % n),))
                   for n in range(17, 0, -1)]
        self.serve("issue-list", backlog)
        self.serve("issue-view-4", backlog[13])
        shown = self.issues(bodies=True)
        self.assertTrue(shown.startswith("17 open issues\n\n#17 Task 17\nState: OPEN\n"))
        self.assertIn(self.issues(number=4), shown)
        self.assertEqual(shown.count("\nState: OPEN\n"), 17)
        self.assertEqual(len(self.calls()), 2, "--bodies reads the backlog in one gh call")
        self.assertIn("body", self.calls()[0].split("--json ")[1])


class IssueFailureTest(IssuesTest):
    def test_without_repo_it_reads_the_current_directory_repository(self):
        self.serve("issue-list", [issue(1, "Here")])
        inside = os.path.join(self.repo, "src")
        os.makedirs(inside)
        self.assertIn("#1 Here", self.issues(repo=None, cwd=inside))

    def test_outside_a_repository_it_fails_naming_the_path(self):
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere)
        self.assertIn("is not inside a git repository", self.failure(repo=None, cwd=elsewhere))

    def test_issues_turned_off_is_an_error_not_an_empty_list(self):
        self.refuse("issue-list", "the 'o/demo' repository has disabled issues\n")
        self.assertEqual(self.failure(), "suede: issues: the 'o/demo' repository has disabled issues")

    def test_not_authenticated_fails_with_the_first_line_of_gh_reason(self):
        self.refuse("issue-list", "To get started with GitHub CLI, please run:  gh auth login\n"
                                  "Alternatively, populate the GH_TOKEN environment variable.\n")
        self.assertEqual(self.failure(bodies=True),
                         "suede: issues: To get started with GitHub CLI, please run:  gh auth login")

    def test_no_github_remote_fails(self):
        self.refuse("issue-list", "\nno git remotes found\n")
        self.assertEqual(self.failure(all=True), "suede: issues: no git remotes found")

    def test_a_warning_before_the_error_does_not_hide_the_error(self):
        self.refuse("issue-view-4", "warning: failed to load config: open /Users/me/.config/gh/config.yml: "
                                    "operation not permitted\n"
                                    "GraphQL: Could not resolve to an Issue with the number of 4. (repository.issue)\n")
        self.assertEqual(self.failure(number=4), "suede: issue #4: GraphQL: Could not resolve to an Issue with the "
                                                 "number of 4. (repository.issue)")

    def test_a_gh_update_notice_before_the_error_does_not_hide_the_error(self):
        self.refuse("issue-view-4", "\n\nA new release of gh is available: 2.40.0 → 2.40.1\n"
                                    "To upgrade, run: brew upgrade gh\n"
                                    "https://github.com/cli/cli/releases/tag/v2.40.1\n\n"
                                    "GraphQL: Could not resolve to an Issue with the number of 4. (repository.issue)\n")
        self.assertEqual(self.failure(number=4), "suede: issue #4: GraphQL: Could not resolve to an Issue with the "
                                                 "number of 4. (repository.issue)")

    def test_a_capitalised_or_qualified_warning_before_the_error_does_not_hide_the_error(self):
        for warning in ("Warning: the field you requested is deprecated",
                        "Deprecation warning: `gh issue view --json projectCards` is deprecated"):
            with self.subTest(warning=warning):
                self.refuse("issue-view-4", warning + "\nGraphQL: Could not resolve to an Issue with the number of 4. "
                                                      "(repository.issue)\n")
                self.assertEqual(self.failure(number=4), "suede: issue #4: GraphQL: Could not resolve to an Issue "
                                                         "with the number of 4. (repository.issue)")

    def test_a_failure_that_gave_only_a_warning_shows_the_warning(self):
        self.refuse("issue-list", "warning: failed to load config: operation not permitted\n")
        self.assertEqual(self.failure(), "suede: issues: warning: failed to load config: operation not permitted")

    def test_a_gh_failure_without_a_reason_still_fails_with_its_status(self):
        open(os.path.join(self.gh_dir, "issue-list.fail"), "w").close()
        self.assertEqual(self.failure(), "suede: issues: gh exited with status 1 and gave no reason")

    def test_a_number_with_a_list_option_is_refused(self):
        self.assertIn("either an issue number or --all/--bodies", self.failure(number=4, all=True))

    def test_only_read_only_gh_subcommands_are_called(self):
        self.serve("issue-list", [issue(1, "One")])
        self.serve("issue-view-1", issue(1, "One"))
        self.issues()
        self.issues(all=True)
        self.issues(bodies=True)
        self.issues(number=1)
        self.assertEqual({tuple(call.split()[:2]) for call in self.calls()}, {("issue", "list"), ("issue", "view")})

    def test_the_command_line_parses_a_number_and_the_list_options(self):
        parsed = cli.build_parser().parse_args(["issues", "--repo", self.repo, "4"])
        self.assertEqual((parsed.handler, parsed.number, parsed.all, parsed.bodies), (cli.cmd_issues, 4, False, False))
        parsed = cli.build_parser().parse_args(["issues", "--all", "--bodies"])
        self.assertEqual((parsed.number, parsed.all, parsed.bodies, parsed.repo), (None, True, True, None))
