import json
import os
import time
from unittest import mock

from suede import cli, lib, night
from tests import fake_github
from tests.test_increments import git, output_of, scratch_layout
from tests.test_merge_when_behind import write
from tests.test_night import NIGHT_SESSION, OPTED_IN, OWNER_SESSION, PR_URL, SCORECARD, begin, issue
from tests.test_standard_follow_ups import LiveMainTest


def opted_in_layout(base):
    """`scratch_layout`, with a suede.json on main that lets the night work in the project."""
    scratch_layout(base)
    repo = os.path.join(base, "demo")
    write(repo, {"suede.json": json.dumps(dict(OPTED_IN, project="demo"))}, "opt in")
    git(repo, "push", "-q", "origin", "main")


class NightSessionTest(LiveMainTest):
    """Project `demo` is opted in and a night is on. The owner wrote issues #5 and #6; a stranger commented on #9.
    PR #7, of the task `list`, is from before the night."""
    layout = staticmethod(opted_in_layout)

    def setUp(self):
        super().setUp()
        git(self.repo, "checkout", "-q", "suede.json")
        self.issues = {number: dict(issue(number, comments=comments), createdAt="2026-12-01T10:00:00Z", body="Fix it.",
                                    labels=[], milestone=None)
                       for number, comments in ((5, []), (6, ["owner"]), (9, ["stranger"]))}
        self.scorecard = os.path.join(os.path.dirname(self.repo), "scorecard.md")
        with open(self.scorecard, "w") as handle:
            handle.write(SCORECARD)
        env = mock.patch.dict(os.environ, {
            "SUEDE_PROJECTS": os.path.join(os.path.dirname(self.repo), "projects.json")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(lib.NIGHT_MARKER, None)
        self.begin()
        self.sit_in(NIGHT_SESSION)

    def begin(self, session=NIGHT_SESSION, max_merges=10):
        begin(session, int(time.time()), max_merges)

    def sit_in(self, session):
        os.environ.update(CLAUDE_CODE_SESSION_ID=session, SUEDE_ACTS_AS="suede")

    def fake_gh(self, args):
        wanted = args[2] if len(args) > 2 else ""
        return super().fake_gh(args[:2] + [wanted.rsplit("/", 1)[-1]] if "/pull/" in wanted else args)

    def fake_api(self, args):
        if args[:2] == ["issue", "view"]:
            return self.issues[int(args[2])]
        if args[:2] == ["issue", "list"]:
            return list(self.issues.values())
        return super().fake_api(args)

    def suede(self, *argv):
        return output_of(cli.main, list(argv))

    def refusal(self, *argv):
        with self.assertRaises(SystemExit) as stopped:
            self.suede(*argv)
        return str(stopped.exception)

    def build_args(self, task, number, tier="R1"):
        return ("dispatch", "--repo", self.repo, "--task", task, "--tier", tier, "--size", "S", "--brief", self.brief,
                "--issue", str(number), "--scorecard", self.scorecard)

    def built(self, task, number, pr_number):
        """The night picks issue `number` as `task`, and its builder opens PR `pr_number`, which a review passes."""
        task_id = self.suede(*self.build_args(task, number)).split("task-id: ")[1].split()[0]
        worktree = os.path.join(self.repo, ".claude", "worktrees", task)
        self.commit(worktree, "build " + task)
        git(worktree, "push", "-q", "origin", "worktree-" + task)
        url = PR_URL.replace("owner", "o") % pr_number
        self.prs[pr_number] = dict(self.pr, number=pr_number, url=url, title="Add " + task, comments=[],
                                   headRefName="worktree-" + task, files=[{"path": "src/%s.py" % task}])
        cli.update_task(task_id, status="pr_open", pr_url=url)
        lib.log_event("pr_opened", task_id=task_id, project="demo", task=task, tier="R1", url=url)
        self.review(pr_number)


class PickTest(NightSessionTest):
    def test_a_good_issue_starts_a_worker_that_closes_it_and_does_not_carry_the_nights_mark(self):
        os.environ[lib.NIGHT_MARKER] = "1"
        self.suede(*self.build_args("dates", 5))
        (call,) = self.claude_calls()
        self.assertIn("Closes #5", call)
        self.assertNotIn(lib.NIGHT_MARKER, os.environ)
        event = self.logged("task_dispatched")[-1]
        self.assertEqual((event["issue"], event["night"], len(event["scorecard"])), (5, night.latest()["id"], 5))

    def test_a_project_opted_in_only_in_the_checkout_is_refused_naming_what_it_lacks(self):
        write(self.repo, {"suede.json": "{}"}, "opt out")
        git(self.repo, "push", "-q", "origin", "main")
        write(self.repo, {"suede.json": json.dumps(OPTED_IN)}, "edited here")
        refusal = self.refusal(*self.build_args("dates", 5))
        for lacking in ("ci_trusted", "deploys_on_merge", "standard_automerge_since"):
            self.assertIn(lacking, refusal)
        self.assertFalse(os.path.exists(self.claude_log), "a worker was started")

    def test_an_issue_a_stranger_commented_on_is_refused(self):
        self.assertIn("someone other than the repo owner", self.refusal(*self.build_args("dates", 9)))

    def test_a_build_without_a_scorecard_is_refused(self):
        self.assertIn("--scorecard", self.refusal(*self.build_args("dates", 5)[:-2]))

    def test_a_slug_with_earlier_work_is_refused_so_that_the_owners_pr_never_counts_as_the_nights(self):
        self.assertIn("pick a new slug", self.refusal(*self.build_args("list", 5)))

    def test_a_merge_that_turned_main_red_stops_new_builds_there(self):
        write(self.repo, {".github/workflows/ci.yml": "on: push\n"}, "add ci")
        git(self.repo, "push", "-q", "origin", "main")
        self.main_runs = [{"path": ".github/workflows/ci.yml", "conclusion": "failure", "html_url": "https://run/2",
                           "created_at": "2026-12-17T23:30:00Z"}]
        self.assertIn("CI on main is red (https://run/2)", self.refusal(*self.build_args("dates", 5)))


class OtherSessionsTest(NightSessionTest):
    def test_the_owners_own_session_dispatches_and_reads_issues_as_before(self):
        self.sit_in(OWNER_SESSION)
        self.suede(*self.build_args("dates", 5)[:-4])
        self.assertNotIn("night", self.logged("task_dispatched")[-1])
        self.assertIn("3 open issues", self.suede("issues", "--repo", self.repo))

    def test_a_session_whose_night_is_over_for_another_can_neither_dispatch_nor_merge(self):
        self.begin(session=OWNER_SESSION)
        for argv in (self.build_args("dates", 5), ("automerge", "--repo", self.repo, "--pr", "7")):
            self.assertIn("no longer the current one", self.refusal(*argv))


class CommandTest(NightSessionTest):
    def test_the_owners_commands_are_refused(self):
        for command, argv in (("merge", ("merge", "--repo", self.repo, "--pr", "7")), ("install", ("install",)),
                              ("init", ("init",)), ("update", ("update",)), ("work", ("work", self.repo, "dates")),
                              ("drift --checked", ("drift", "--repo", self.repo, "--checked")),
                              ("night start", ("night", "start"))):
            self.assertIn("the night session cannot run `suede %s`" % command, self.refusal(*argv))
        self.assertIn("nothing to review", self.suede("drift", "--repo", self.repo))

    def test_issues_shows_only_what_the_owner_wrote_and_counts_the_rest(self):
        for argv in ((), ("--bodies",), ("--all",)):
            shown = self.suede("issues", "--repo", self.repo, *argv)
            self.assertIn("1 issue hidden", shown)
            self.assertIn("#6", shown)
            self.assertNotIn("#9", shown)
        self.assertIn("#5 Dates", self.suede("issues", "5", "--repo", self.repo))
        self.assertIn("#9 is hidden", self.refusal("issues", "9", "--repo", self.repo))


class MergeTest(NightSessionTest):
    def test_a_pr_the_night_built_merges_up_to_the_cap_and_a_pr_from_before_it_does_not(self):
        self.review(7)
        self.refused(7, "this night did not build it")
        self.built("dates", 5, 12)
        with mock.patch.object(night, "latest", return_value=dict(night.latest(), max_merges=1)):
            merged, shown = self.run_merge(12)
            self.assertTrue(merged, shown)
            self.assertEqual(self.logged("merged")[-1]["night"], night.latest()["id"])
            self.refused(7, "merge cap, 1")

    def test_a_suede_json_edited_in_the_checkout_holds_the_merge(self):
        self.built("dates", 5, 12)
        self.contract(dict(OPTED_IN, project="demo", high_risk_paths=[]))
        self.refused(12, "suede.json in the checkout differs from origin's main")


class ReportTest(NightSessionTest):
    def test_the_report_shows_what_merged_what_waits_and_what_was_skipped(self):
        self.built("dates", 5, 12)
        self.assertTrue(self.run_merge(12)[0])
        self.suede(*self.build_args("zones", 6))
        self.suede("night", "skip", "--project", "demo", "--issue", "8", "--reason", "needs a design choice")
        self.sit_in(OWNER_SESSION)
        self.suede("night", "stop")
        shown = self.suede("night", "report")
        self.assertIn("Merged: 1\n  demo #5 · Add dates · https://github.com/o/demo/pull/12 (R1)", shown)
        self.assertIn("Waiting for you: 1\n  demo #6 · zones: its build is still running", shown)
        self.assertIn("Skipped: 1\n  demo #8: needs a design choice", shown)
        with open(shown.strip().rsplit(": ", 1)[1]) as handle:
            full = handle.read()
        self.assertIn("`git fetch origin main && git switch -c revert-12 origin/main && git revert --no-edit %s"
                      % self.prs[12]["mergeCommit"]["oid"], full)
        self.assertIn("1. yes: one commit, no stored data", full)
        self.sit_in(NIGHT_SESSION)
        self.assertIn("stopped at", self.refusal(*self.build_args("more", 6)))

    def test_a_pr_that_the_host_no_longer_has_is_not_reported_as_never_opened(self):
        self.built("dates", 5, 12)
        with fake_github.says(lambda args: None):
            shown = self.suede("night", "report")
        self.assertIn("demo #5 · dates: not known to be merged: suede: no PR found at https://github.com/o/demo/pull/12",
                      shown)
        self.assertNotIn("left no PR", shown)
