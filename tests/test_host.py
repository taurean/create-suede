"""What `github.py` makes of the ways `gh` answers, or does not."""
import json
import unittest
from unittest import mock

from suede import github, host
from tests import fake_github


def failing(said, code=1):
    return mock.patch.object(github, "run_gh", return_value=github.subprocess.CompletedProcess([], code, "", said))


class FailureTest(unittest.TestCase):
    def assert_read_as(self, kind, *said):
        for words in said:
            with self.subTest(gh=words), failing(words), self.assertRaises(host.Failure) as raised:
                host.issues(".", closed_too=False, whole=False)
            self.assertIs(type(raised.exception), kind, words)

    def test_each_cause_is_its_own_failure(self):
        self.assert_read_as(host.SignedOut, "To get started with GitHub CLI, please run:  gh auth login",
                            "HTTP 401: Bad credentials (https://api.github.com/graphql)")
        self.assert_read_as(host.Offline, "error connecting to api.github.com",
                            'Post "https://api.github.com/graphql": dial tcp: lookup api.github.com: no such host',
                            'Get "https://api.github.com/": net/http: TLS handshake timeout')
        self.assert_read_as(host.NoAccess, "gh: Not Found (HTTP 404)", "HTTP 403: Resource not accessible by integration",
                            "GraphQL: Could not resolve to a Repository with the name 'o/demo'. (repository)")
        self.assert_read_as(host.NotOnHost, "no git remotes found",
                            "none of the git remotes configured for this repository point to a known GitHub host.")
        self.assert_read_as(host.NotFound,
                            "GraphQL: Could not resolve to an issue or pull request with the number of 9. (repository)")

    def test_a_name_that_sounds_like_a_cause_is_not_one(self):
        self.assert_read_as(host.Failure, "the 'o/fix-timeout' repository has disabled issues",
                            "a pull request for branch \"worktree-connection-refused\" already exists")

    def test_a_call_that_takes_too_long_is_offline_and_a_missing_program_is_named(self):
        host.name(".")  # which asks git once
        for error, kind in ((github.subprocess.TimeoutExpired("gh", 3), host.Offline),
                            (FileNotFoundError("gh"), host.NotInstalled)):
            with mock.patch("subprocess.run", side_effect=error), self.assertRaises(kind):
                host.open_issues(".")

    def test_an_answer_that_is_no_json_or_lacks_a_field_is_unreadable(self):
        for printed in ("", "<html>", '[{"number": 5, "title": "Dates"}]'):
            answer = github.subprocess.CompletedProcess([], 0, printed, "")
            with self.subTest(printed=printed), mock.patch.object(github, "run_gh", return_value=answer), \
                    self.assertRaises(host.Unreadable) as raised:
                host.open_issues(".")
            self.assertIn("GitHub's answer cannot be read", str(raised.exception))


class NoneFoundTest(unittest.TestCase):
    """An answer of none is no failure."""

    def test_a_branch_without_a_pull_request_has_none(self):
        with failing('no pull requests found for branch "worktree-fix-timeout"'):
            self.assertIsNone(host.pull_request_from(".", "worktree-fix-timeout"))

    def test_a_project_that_is_not_on_the_host_has_no_pull_request(self):
        with failing("no git remotes found"):
            self.assertIsNone(host.pull_request_from(".", "worktree-list"))

    def test_a_pull_request_without_checks_has_an_empty_list(self):
        with failing("no checks reported on the 'worktree-list' branch"):
            self.assertEqual(host.checks(".", host.PullRequest(7, "#7")), [])

    def test_checks_that_failed_are_read_although_gh_exits_with_an_error(self):
        row = {"name": "test", "bucket": "fail", "workflow": "ci", "link": "", "startedAt": "2026-12-16T10:00:00Z",
               "completedAt": "2026-12-16T10:02:00Z"}
        answer = github.subprocess.CompletedProcess([], 1, json.dumps([row]), "")
        with mock.patch.object(github, "run_gh", return_value=answer):
            (check,) = host.checks(".", host.PullRequest(7, "#7"))
        self.assertEqual((check.name, check.bucket, check.completed - check.started), ("test", "fail", 120))


class UpdateTest(unittest.TestCase):
    """GitHub moves a pull request to a pushed commit by itself, so `gh` is run only for what else changed."""

    def changed(self, was_draft, **given):
        commands = []
        with fake_github.says(changes=commands.append):
            host.update_pull_request(".", host.PullRequest(7, "#7", draft=was_draft), **given)
        return [command[1:3] for command in commands]

    def test_only_what_changed_is_sent(self):
        self.assertEqual(self.changed(False), [])
        self.assertEqual(self.changed(False, draft=False), [])
        self.assertEqual(self.changed(True, draft=False, words=("Add list", "Body")), [["pr", "edit"], ["pr", "ready"]])


if __name__ == "__main__":
    unittest.main()
