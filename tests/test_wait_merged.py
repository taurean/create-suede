"""`suede wait --merged` on the pull request of another goal: each pause brings on the next thing that happens to it."""
import time
from unittest import mock

from suede import cli, ledger, lib
from tests.mac import Mac
from tests.tangled import SUEDE, git, layout_with_a_pull_request
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_tangled_commands import CommandTest

ON_TANGLED = "https://tangled.org/ada.example/pantry/pulls/"


class Clock:
    """Stands in for the clock of `cli`. `events` are what happens during each pause, in order, and `at` names the
    minute of one that comes later."""

    def __init__(self, test):
        self.began = self.now = time.time()
        self.events, self.at, self.pauses = [], {}, []
        patcher = mock.patch.object(cli, "time", mock.Mock(wraps=time, sleep=self.pause, time=lambda: self.now))
        patcher.start()
        test.addCleanup(patcher.stop)

    def minutes(self):
        return (self.now - self.began) / 60

    def pause(self, seconds):
        self.pauses.append(seconds)
        self.now += seconds
        if self.events:
            self.events.pop(0)()
        for minute in [each for each in self.at if self.minutes() >= each]:
            self.at.pop(minute)()


def nothing():
    pass


class OnGitHubTest(Mac):
    def setUp(self):
        super().setUp()
        self.clock = Clock(self)
        self.number, self.head = self.open_pr(), git(self.task, "rev-parse", "HEAD")
        self.url = "https://github.com/someone/pantry/pull/%d" % self.number
        self.merged = ("#%d merged: %s\n" % (self.number, self.url), 0)

    def wait(self, *more, pr=None, where=("--project", "pantry")):
        return self.suede("wait", "--merged", str(pr or self.number), *where, *more)

    def becomes(self, state):
        """As a button on GitHub's page does it, so Suede's own log knows nothing of it."""
        with self.on_github() as pantry:
            pantry["prs"][str(self.number)].update(state=state, headRefOid=self.head)

    def merges(self):
        self.becomes("MERGED")

    def test_a_merge_on_the_hosts_page_two_polls_later_ends_the_wait(self):
        self.clock.events = [nothing, self.merges]
        self.assertEqual(self.wait(), self.merged)
        self.assertEqual(len(self.clock.pauses), 2)
        self.assertEqual([event for event in ledger.read_events() if event["event"] == "merged"], [])

    def test_one_that_merged_before_is_answered_without_a_pause_by_number_link_or_folder(self):
        self.patch(lib, "origins", lambda root: ["git@github.com:someone/pantry.git"])
        self.merges()
        for said in (self.wait(), self.wait(pr=self.url), self.wait(where=("--repo", self.pantry))):
            self.assertEqual(said, self.merged)
        self.assertEqual(self.clock.pauses, [])

    def test_one_closed_while_waiting_is_never_said_to_have_merged(self):
        self.clock.events = [lambda: self.becomes("CLOSED")]
        self.assertEqual(self.wait(), ("#%d was closed without merging: %s\n" % (self.number, self.url), 0))

    def test_a_number_of_nothing_or_of_an_issue_is_no_pull_request(self):
        for number in (999, 42):
            self.assertEqual(self.wait(pr=number), ("suede: no PR #%d in pantry\n" % number, 1))
        self.assertEqual(self.clock.pauses, [])

    def test_a_network_that_drops_is_waited_out_from_the_first_question_on(self):
        self.github.goes_offline()
        self.clock.events = [nothing, self.github.comes_back, self.github.goes_offline, nothing,
                             lambda: (self.github.comes_back(), self.merges())]
        self.assertEqual(self.wait(), self.merged)
        self.assertEqual(len(self.clock.pauses), 5)

    def test_a_login_that_ends_while_waiting_ends_the_wait_with_the_command_to_sign_in(self):
        self.clock.events = [lambda: setattr(self.github, "signed_in", False)]
        said, code = self.wait()
        self.assertEqual(code, 1)
        self.assertIn("cannot read PR #%d: " % self.number, said)
        self.assertIn("gh auth login", said)
        self.assertNotRegex(said, "merged|closed")

    def test_out_of_time_without_the_network_it_blames_the_network(self):
        self.github.goes_offline()
        said, code = self.wait("--timeout", "2")
        self.assertEqual(code, 1)
        self.assertIn("GitHub could not be reached", said)
        self.assertNotIn("still open", said)
        self.assertIn("suede wait --merged %d --project pantry --timeout 2" % self.number, said)

    def test_a_task_and_a_pull_request_are_never_mixed(self):
        for words in ([], ["pantry-x-1", "--merged", "7"], ["pantry-x-1", "--project", "pantry"],
                      ["pantry-x-1", "--repo", self.pantry], ["--project", "pantry"], ["--merged", "list"]):
            said, code = self.suede("wait", *words)
            self.assertEqual(code, 2, words)
            self.assertIn("suede wait", said)


class OnTangledTest(CommandTest):
    layout = staticmethod(layout_with_a_pull_request)

    def setUp(self):
        super().setUp()
        self.clock = Clock(self)

    def wait(self, pr="1", *more):
        return self.suede("wait", "--merged", pr, "--project", "pantry", *more)

    def completes(self):
        self.change_ticket(state="completed")

    def test_a_key_and_its_link_both_find_it_and_the_key_has_no_number_sign(self):
        self.change(keys="records")
        key = self.everyone.opens_pull_request(SUEDE, "Add more", GOOD_BODY, git(self.worktree, "rev-parse", "HEAD"),
                                               "worktree-list")
        self.assertRegex(key, "^[a-z0-9]{13}$")
        self.change_ticket(key, state="completed")
        for given in (key, ON_TANGLED + key):
            self.assertEqual(self.wait(given), "%s merged: %s\n" % (key, ON_TANGLED + key))

    def test_one_closed_while_waiting_is_never_said_to_have_merged(self):
        self.clock.events = [lambda: self.change_ticket(state="closed")]
        self.assertEqual(self.wait(), "#1 was closed without merging: %s1\n" % ON_TANGLED)

    def test_an_issue_is_no_pull_request(self):
        self.everyone.files_issue(SUEDE, "Broken", "It is.")
        self.assertEqual(self.refused("wait", "--merged", "2", "--project", "pantry"), "suede: no PR #2 in pantry")

    def test_a_dropped_network_is_waited_out_and_an_ended_login_is_not(self):
        self.goes_offline()
        self.clock.events = [self.comes_back, self.goes_offline, self.comes_back, self.ends_login]
        said = self.refused("wait", "--merged", "1", "--project", "pantry")
        self.assertEqual(len(self.clock.pauses), 4)
        self.assertIn("cannot read PR #1: ", said)
        self.assertIn("suede setup --tangled", said)
        self.assertNotRegex(said, "merged|closed")

    def test_it_still_waits_after_an_hour_and_asks_at_least_once_a_minute(self):
        self.clock.at = {61: self.completes}
        self.assertEqual(self.wait(), "#1 merged: %s1\n" % ON_TANGLED)
        self.assertAlmostEqual(self.clock.minutes(), 61, delta=1)
        self.assertLess(max(self.clock.pauses), 60)

    def test_after_two_hours_it_says_that_it_is_still_open_and_how_to_go_on(self):
        said = self.refused("wait", "--merged", ON_TANGLED + "1", "--project", "pantry")
        self.assertEqual(self.clock.minutes(), 120)
        self.assertIn("#1 is still open after 120 minutes: %s1" % ON_TANGLED, said)
        self.assertIn("suede wait --merged %s1 --project pantry --timeout 120" % ON_TANGLED, said)

    def test_a_merge_in_the_last_pause_is_not_missed(self):
        self.clock.at = {2: self.completes}
        self.assertEqual(self.wait("1", "--timeout", "2"), "#1 merged: %s1\n" % ON_TANGLED)
