import datetime
import json
import os
import subprocess
import time
import types
import unittest
from unittest import mock

from suede import cli, lib
from tests.slow import slow
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_increments import ci_check, commit, git, output_of, verdict
from tests.test_standard_automerge import SWITCHED_ON, StandardTest

SUSPENDED_BY_REVERT = "suspended since #7 was reverted; move `standard_automerge_since` to resume"


def build(repo, task):
    """What a builder session for `task` leaves: a commit on a branch from main, pushed from its worktree."""
    worktree = os.path.join(repo, ".claude", "worktrees", task)
    git(repo, "worktree", "add", "-q", worktree, "-b", "worktree-" + task, "origin/main")
    commit(worktree, "build " + task)
    git(worktree, "push", "-q", "-u", "origin", "worktree-" + task)


class LiveMainTest(StandardTest):
    """Repo `demo` switched on, with R1 PR #7 (task `list`) open. Merging squashes the PR onto origin's main as
    GitHub does, and a PR is behind by the commits main has that its head does not."""

    def setUp(self):
        self.prs = {}
        self.ci = {}
        super().setUp()
        self.pr.update(body=self.body("R1"), files=[{"path": "src/list.py"}])
        self.prs[7] = self.pr

    def body(self, tier):
        return GOOD_BODY + "\n<!-- suede: tier=%s -->\n" % tier

    def fake_gh(self, args, cwd=None):
        if args[:2] != ["pr", "view"]:
            return None
        wanted = args[2] if len(args) > 2 else "7"
        for pr in self.prs.values():
            if wanted in (str(pr["number"]), pr["headRefName"]):
                return dict(pr, headRefOid=git(self.origin, "rev-parse", pr["headRefName"]))
        return None

    def open_pr(self, number, task, tier="R1", files=("src/%s.py",)):
        """A build of `task`, dispatched at `tier`, has committed on a branch from main and opened PR `number`."""
        build(self.repo, task)
        self.pr_opened(number, task, tier, files)

    def pr_opened(self, number, task, tier="R1", files=("src/%s.py",)):
        """PR `number` is open from the branch that `build` pushed for `task`."""
        url = "https://github.com/o/demo/pull/%d" % number
        self.prs[number] = {"number": number, "url": url, "title": "Add " + task, "state": "OPEN", "isDraft": False,
                            "body": self.body(tier), "headRefName": "worktree-" + task, "baseRefName": "main",
                            "comments": [], "files": [{"path": name.replace("%s", task)} for name in files]}
        self.record_dispatch("demo-%s-1" % task, task=task, tier=tier, pr_url=url)

    def dispatch_task(self, task, tier, fixes=None):
        args = types.SimpleNamespace(repo=self.repo, task=task, tier=tier, size="S", brief=self.brief, role="build",
                                     cloud=False, force=True, final=False, fixes=fixes, issue=None, fix_round=False)
        return output_of(cli.cmd_dispatch, args).split("task-id: ")[1].split()[0]

    def review(self, number):
        """A dispatched reviewer has recorded a pass on the head of PR `number`."""
        pr = self.prs[number]
        self.attested(verdict("pass", git(self.origin, "rev-parse", pr["headRefName"])), pr=pr)

    def squash(self, branch, subject):
        """Squashes `branch` onto origin's main with `subject`, as GitHub's squash merge does; returns the commit."""
        tree = git(self.origin, "merge-tree", "--write-tree", "main", branch)
        sha = git(self.origin, "-c", "user.name=GitHub", "-c", "user.email=noreply@example.com", "commit-tree", tree,
                  "-p", "main", "-m", subject)
        git(self.origin, "update-ref", "refs/heads/main", sha)
        return sha

    def run_merge(self, number, automatic=True):
        """Runs `suede automerge` (or `suede merge`) on PR `number`; returns (merged, printed text)."""
        real_must = cli.must

        def gh(args, cwd=None):
            if args[:2] == ["pr", "checks"]:
                return [ci_check(bucket=self.ci.get(int(args[2]), "pass"))]
            return self.fake_gh(args)

        def must(cmd, cwd=None):
            if cmd[:3] == ["gh", "pr", "merge"]:
                pr = self.prs[int(cmd[3])]
                sha = self.squash(pr["headRefName"], "%s (#%d)" % (pr["title"], pr["number"]))
                pr.update(state="MERGED", mergeCommit={"oid": sha})
                return ""
            return real_must(cmd, cwd)

        handler = cli.cmd_automerge if automatic else cli.cmd_merge
        args = types.SimpleNamespace(pr=number, repo=self.repo, without_test=False)
        with mock.patch.object(cli, "gh_json", side_effect=gh), mock.patch.object(cli, "must", side_effect=must):
            try:
                return True, output_of(handler, args)
            except SystemExit as stopped:
                return False, str(stopped)

    def merged(self, number, automatic=True):
        self.review(number)
        merged, shown = self.run_merge(number, automatic)
        self.assertTrue(merged, shown)
        return shown

    def refused(self, number, expected):
        merged, shown = self.run_merge(number)
        self.assertFalse(merged, shown)
        self.assertIn(expected, shown)
        return shown

    def owner_reverts(self, number):
        """The owner merges a revert of PR `number` made with `git revert` on main."""
        git(self.repo, "revert", "--no-edit", self.prs[number]["mergeCommit"]["oid"])
        git(self.repo, "push", "-q", "origin", "main")

    def drift(self, checked=False):
        return output_of(cli.cmd_drift, types.SimpleNamespace(repo=self.repo, checked=checked))


class SuspensionTest(LiveMainTest):
    def test_a_revert_of_an_automatic_r1_merge_suspends_r1_automerge(self):
        self.merged(7)
        self.owner_reverts(7)
        self.open_pr(8, "other")
        self.review(8)
        shown = self.refused(8, SUSPENDED_BY_REVERT)
        self.assertIn("changed files put this at R1; only R2 merges without the user", shown)

    def test_a_follow_up_fix_suspends_r1_automerge_before_it_merges(self):
        self.merged(7)
        self.dispatch_task("fix-list", "R1", fixes=7)
        self.open_pr(8, "other")
        self.review(8)
        self.refused(8, "suspended since task `fix-list` was dispatched with `--fixes 7`; move "
                        "`standard_automerge_since` to resume")

    def test_r2_still_merges_automatically_in_a_suspended_repo(self):
        self.merged(7)
        self.owner_reverts(7)
        self.open_pr(8, "docs", tier="R2", files=("README.md",))
        shown = self.merged(8)
        self.assertIn("automatically, R2", shown)

    def test_a_revert_of_an_r1_pr_the_owner_merged_does_not_suspend(self):
        self.merged(7, automatic=False)
        self.owner_reverts(7)
        self.open_pr(8, "other")
        self.assertIn("automatically, R1", self.merged(8))

    @slow("three merge attempts and a revert against a real origin")
    def test_moving_the_date_past_the_follow_up_lifts_it(self):
        self.contract(dict(SWITCHED_ON, standard_automerge_since="2026-11-01"))
        self.merged(7)
        self.backdate_merge(7, "2026-11-20")
        self.owner_reverts(7)
        self.open_pr(8, "other")
        self.review(8)
        self.refused(8, SUSPENDED_BY_REVERT)
        self.contract(dict(SWITCHED_ON, standard_automerge_since="2026-11-21"))
        self.assertIn("automatically, R1", self.merged(8))

    def backdate_merge(self, number, day):
        path = lib.state_path("ledger", "events.jsonl")
        noon = time.mktime(datetime.datetime.fromisoformat(day + "T12:00:00").timetuple())
        events = [json.loads(line) for line in open(path).read().splitlines()]
        for event in events:
            if event["event"] == "merged" and event["url"] == self.prs[number]["url"]:
                event["ts"] = int(noon)
        with open(path, "w") as handle:
            handle.write("".join(json.dumps(event) + "\n" for event in events))


class FutureDateTest(LiveMainTest):
    def test_a_switch_date_in_the_future_does_not_switch_r1_on_yet(self):
        later = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
        self.contract(dict(SWITCHED_ON, standard_automerge_since=later))
        self.review(7)
        shown = self.refused(7, "`standard_automerge_since` in suede.json is %s, a future date; R1 merges "
                                "automatically from that day on" % later)
        self.assertIn("changed files put this at R1; only R2 merges without the user", shown)


class MergedTest(LiveMainTest):
    def test_an_automatic_r1_merge_prints_the_merge_its_revert_and_the_drift_count(self):
        shown = self.merged(7).splitlines()
        sha = self.prs[7]["mergeCommit"]["oid"]
        self.assertEqual(shown, [
            "merged https://github.com/o/demo/pull/7 (automatically, R1)",
            "revert: git fetch origin main && git switch -c revert-7 origin/main && git revert --no-edit %s && "
            "git push -u origin revert-7 && gh pr create --fill && git switch -" % sha,
            "drift: 1 automatic R1 merge since R1 automerge began",
            "pulled %s to %s" % (self.repo, sha[:7])])

    def test_the_printed_revert_once_merged_suspends_r1_automerge(self):
        revert = self.merged(7).splitlines()[1][len("revert: "):]
        subprocess.run(["sh", "-c", revert.replace("gh pr create --fill", "true")], cwd=self.repo, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subject = git(self.origin, "log", "-1", "--format=%s", "revert-7")
        self.squash("revert-7", subject + " (#9)")
        self.open_pr(8, "other")
        self.review(8)
        self.refused(8, SUSPENDED_BY_REVERT)

    def test_two_r1_prs_ready_at_once_merge_one_after_the_other(self):
        self.open_pr(8, "other")
        self.review(7)
        self.review(8)
        merged, shown = self.run_merge(7)
        self.assertTrue(merged, shown)
        merged, shown = self.run_merge(8)
        self.assertTrue(merged, shown)
        self.assertIn("drift: 2 automatic R1 merges", shown)


class DriftTest(LiveMainTest):
    def earlier_automatic_merges(self, count):
        main = git(self.origin, "rev-parse", "main")
        for number in range(100, 100 + count):
            lib.log_event("merged", url="https://github.com/o/demo/pull/%d" % number, project="demo", tier="R1",
                          automatic=True, base_sha=main)
        return main

    def test_the_tenth_automatic_r1_merge_says_a_drift_review_is_due_with_its_range(self):
        start = self.earlier_automatic_merges(9)
        shown = self.merged(7)
        end = git(self.origin, "rev-parse", "main")
        self.assertIn("drift review due: 10 automatic R1 merges since R1 automerge began; review %s..%s, then "
                      "`suede drift --project demo --checked`" % (start[:8], end[:8]), shown)
        self.assertIn("range: %s..%s" % (start[:8], end[:8]), self.drift())

    def test_merges_short_of_ten_print_only_the_count(self):
        self.earlier_automatic_merges(7)
        shown = self.merged(7)
        self.assertIn("drift: 8 automatic R1 merges since R1 automerge began", shown)
        self.assertNotIn("drift review due", shown)

    @slow("two merges and four drift reports against a real origin")
    def test_a_recorded_check_starts_the_count_and_the_range_again(self):
        self.earlier_automatic_merges(9)
        self.merged(7)
        checked = git(self.origin, "rev-parse", "main")
        self.assertEqual(self.drift(checked=True), "drift check recorded at %s; the count starts again\n" % checked[:8])
        self.assertEqual(self.drift(), "0 automatic R1 merges since the last drift check; nothing to review\n")
        self.open_pr(8, "other")
        self.assertIn("drift: 1 automatic R1 merge since the last drift check", self.merged(8))
        end = git(self.origin, "rev-parse", "main")
        self.assertEqual(self.drift(), "1 automatic R1 merge since the last drift check\nrange: %s..%s\n"
                         % (checked[:8], end[:8]))
        self.assertEqual(git(self.origin, "log", "--format=%s", "%s..%s" % (checked, end)), "Add other (#8)")

    def test_r2_merges_are_not_counted(self):
        self.open_pr(8, "docs", tier="R2", files=("README.md",))
        self.merged(8)
        self.assertEqual(self.drift(), "0 automatic R1 merges since R1 automerge began; nothing to review\n")

    def test_a_worker_session_cannot_run_suede_drift(self):
        for checked in (False, True):
            with mock.patch.object(os, "getcwd", return_value=self.worktree), self.assertRaises(SystemExit) as refused:
                self.drift(checked=checked)
            self.assertIn("`suede drift` is the orchestrator's", str(refused.exception))
        self.assertEqual([event for event in self.logged("drift_checked")], [])


if __name__ == "__main__":
    unittest.main()
