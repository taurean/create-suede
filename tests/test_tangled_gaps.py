"""What `suede merge` and `suede automerge` refuse on Tangled because CI there cannot tell."""
import json
import os
import unittest

from suede import host, identity
from tests.tangled import WithTangled, commit, environment, git, layout_with_a_pull_request, stand_in
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_tangled_commands import CommandTest


MARKED = "total = 0  # FIXME: add up\n"
RAISED = "Raises limit: test_all_seconds 30 -> 45"
RAISE = "the PR description: a limit in suede.json is looser than on origin/main; `## Ask` must have `%s`" % RAISED
MARKER = "stub or hack markers added:\n    cart.py: total = 0  # FIXME: add up"


def with_limit(seconds, **more):
    return json.dumps(dict({"project": "pantry", "budgets": {"test_all_seconds": seconds}}, **more))


def layout_with_gaps(base):
    """The latest round of the green pull request raises the base's limit and leaves something to do."""
    layout_with_a_pull_request(base)
    env, repo = environment(base), os.path.join(base, "pantry")
    worktree = os.path.join(repo, ".claude", "worktrees", "list")
    commit(repo, "suede.json", with_limit(30))
    git(repo, "push", "-q", "origin", "main", env=env)
    git(worktree, "rebase", "-q", "main")
    commit(worktree, "suede.json", with_limit(45))
    head = commit(worktree, "cart.py", MARKED)
    git(worktree, "push", "-q", "-f", "origin", "HEAD:refs/heads/worktree-list", env=env)
    stand_in.answer(["pull", "resubmit", "1", "--head", head, "--repo", "ada.example/pantry"],
                    dict(env, TANGLED_STATE_DIR=os.path.join(base, "state", identity.LOGIN)), None)


class GapTest(WithTangled):
    layout = staticmethod(layout_with_gaps)

    def setUp(self):
        super().setUp()
        self.pr = host.pull_request(self.repo, 1)
        self.found = host.checks(self.repo, self.pr)

    def gaps(self, **changed):
        """Read from the main checkout, which is not on the pull request's commit."""
        return host.ci_gaps(self.repo, self.pr._replace(**changed), self.found)

    def test_a_raised_limit_is_a_gap_until_ask_states_it(self):
        self.assertEqual(self.gaps(), [RAISE, MARKER])
        self.assertEqual(self.gaps(body=GOOD_BODY.replace("Merge?", RAISED + ". Merge?")), [MARKER])

    def test_a_marker_in_a_file_that_the_project_ignores_is_none(self):
        ignoring = commit(self.worktree, "suede.json", with_limit(45, marker_ignore=["cart.py"]))
        self.assertEqual(self.gaps(head=ignoring), [RAISE])

    def test_what_the_base_changed_later_does_not_count(self):
        commit(self.repo, "suede.json", with_limit(20))
        commit(self.repo, "later.py", MARKED)
        git(self.repo, "push", "-q", "origin", "main")
        self.assertEqual(self.gaps(), [RAISE, MARKER])

    def test_a_suede_json_that_cannot_be_read_is_a_gap(self):
        (gap,) = self.gaps(head=commit(self.worktree, "suede.json", "{"))
        self.assertIn("suede.json is not valid JSON", gap)


class LeftToTheMergeTest(CommandTest):
    layout = staticmethod(layout_with_gaps)

    def assert_refused(self, command):
        self.verdict()
        os.chdir(self.repo)
        said = self.refused(command, "--pr", "1")
        self.assertIn(RAISE, said)
        self.assertIn(MARKER, said)
        self.assertNotIn("CI is not green", said)

    def test_merge_refuses_a_raised_limit_that_ask_does_not_state_and_an_added_marker(self):
        self.assert_refused("merge")

    def test_automerge_refuses_them_too(self):
        self.assert_refused("automerge")


if __name__ == "__main__":
    unittest.main()
