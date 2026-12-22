"""The goal clock, the steps and the week table, read from `suede ledger` as the owner sees them."""
import types
from unittest import mock

from suede import cli, lib
from tests import fake_github
from tests import test_ledger
from tests.test_increments import output_of
from tests.test_ledger import START, at, merged, opened, reviewed, tested

ORCHESTRATOR = "orchestrator-1"


def labelled(minute, session=ORCHESTRATOR, task="list"):
    return at(minute, "goal_started", project="demo", task=task, session=session)


def dispatched(minute, role="build", task_id=None, orchestrator=ORCHESTRATOR, **fields):
    return test_ledger.dispatched(minute, role, task_id=task_id, orchestrator=orchestrator, **fields)


def turn(began, ended, pending=0, owner=True, session=ORCHESTRATOR, **fields):
    return at(ended, "turn_ended", session=session, project="demo", task="main", pending=pending,
              began=START + int(began * 60), owner=owner, **fields)


def worker_started(minute, session, task_id, source="startup"):
    return at(minute, "session_start", session=session, task_id=task_id, source=source)


def worker_turn(began, ended, claude_minutes, session, task_id, pending=0):
    return turn(began, ended, pending, session=session, task_id=task_id, claude_seconds=claude_minutes * 60)


def in_order(*events):
    return sorted(events, key=lambda event: event["ts"])


class GoalClockTest(test_ledger.LedgerTest):
    def after_block(self, events, number=7):
        """What the PR block prints below the three lines it always had."""
        lines = self.ledger(in_order(*events)).splitlines()
        heading = next(index for index, line in enumerate(lines) if line.endswith("· #%d" % number))
        rest = []
        for line in lines[heading + 3:]:
            if not line.startswith("    "):
                break
            rest.append(line.strip())
        return rest

    def goal_line(self, *events):
        return self.after_block(events)[0]


class OwnerWaitTest(GoalClockTest):
    def test_planning_counts_from_the_prompt_that_named_the_goal(self):
        self.assertEqual(self.goal_line(
            labelled(1), turn(0, 2, pending=1), dispatched(12), turn(11, 12.5, pending=1, owner=False),
            opened(20), dispatched(20.5, "review"), turn(20, 21, pending=1, owner=False), reviewed(24, "pass", 0)),
            "goal 24.0m")

    def test_three_hours_waiting_for_approval_of_the_brief_are_left_out(self):
        self.assertEqual(self.goal_line(
            labelled(1), turn(0, 10), dispatched(191), turn(190, 192, pending=1), opened(200),
            dispatched(201, "review"), turn(200, 202, pending=1, owner=False), reviewed(204, "pass", 0)),
            "goal 24.0m")

    def test_time_between_turns_counts_while_a_builder_runs(self):
        self.assertEqual(self.goal_line(
            labelled(1), dispatched(2), turn(0, 3, pending=1), opened(20), dispatched(21, "review"),
            turn(20, 22, pending=1, owner=False), reviewed(25, "pass", 0)), "goal 25.0m")

    def test_a_message_from_another_session_does_not_make_an_owner_wait(self):
        self.assertEqual(self.goal_line(
            labelled(1), turn(0, 5), dispatched(16), turn(15, 17, pending=1, owner=False), opened(20),
            dispatched(20.5, "review"), reviewed(24, "pass", 0)), "goal 24.0m")

    def test_an_unrelated_question_ends_one_wait_and_a_new_one_begins_after_the_answer(self):
        self.assertEqual(self.goal_line(
            labelled(1), turn(0, 10), turn(60, 62), dispatched(101), turn(100, 103, pending=1), opened(110),
            dispatched(111, "review"), reviewed(115, "pass", 0)), "goal 27.0m")

    def test_an_unrelated_question_while_a_builder_runs_changes_nothing(self):
        self.assertEqual(self.goal_line(
            labelled(1), dispatched(2), turn(0, 3, pending=1), turn(8, 9, pending=1), opened(10),
            dispatched(11, "review"), reviewed(15, "pass", 0)), "goal 15.0m")

    def test_a_prompt_queued_before_the_turn_ended_is_no_wait_and_never_a_negative_one(self):
        self.assertEqual(self.goal_line(
            labelled(1), turn(0, 10), dispatched(12), turn(6, 13, pending=1), opened(20), dispatched(21, "review"),
            reviewed(24, "pass", 0)), "goal 24.0m")

    def test_a_goal_waiting_on_its_owner_still_counts_while_another_goal_builds_in_the_session(self):
        output = self.ledger(in_order(
            labelled(1), labelled(2, task="other"), dispatched(3, task="other"), turn(0, 4, pending=1),
            dispatched(30), turn(29, 31, pending=2), opened(35), dispatched(36, "review"), reviewed(40, "pass", 0),
            opened(20, number=8, task="other"), dispatched(21, "review", task="other"),
            dict(reviewed(25, "pass", 0, number=8), task="other")))
        self.assertIn("goal 40.0m", output)
        self.assertIn("goal 25.0m", output)

    def test_a_turn_that_ended_twice_is_one_turn(self):
        self.assertEqual(self.goal_line(
            labelled(1), dispatched(2), turn(0, 3), turn(0, 4, pending=1), opened(10), dispatched(11, "review"),
            reviewed(15, "pass", 0)), "goal 15.0m")


class EndOfTheClockTest(GoalClockTest):
    PLANNED = (labelled(1), dispatched(2, tier="R0"), turn(0, 3, pending=1), opened(10, tier="R0"))

    def test_an_r0_goal_ends_at_its_hands_on_test_whether_it_passed_or_was_blocked(self):
        for result in ("pass", "blocked"):
            with self.subTest(result=result):
                self.assertEqual(self.goal_line(*self.PLANNED, dispatched(11, "review"), reviewed(13, "pass", 0),
                                                dispatched(14, "test"), tested(20, result)), "goal 20.0m")

    def test_an_r0_goal_with_only_its_review_is_not_finished(self):
        self.assertEqual(self.goal_line(*self.PLANNED, reviewed(13, "pass", 0)), "goal not finished")

    def test_a_pr_a_reviewer_raised_also_waits_for_the_hands_on_test(self):
        begun = (labelled(1), dispatched(2), turn(0, 3, pending=1), opened(10),
                 dict(reviewed(13, "pass", 0), raised=True))
        self.assertEqual(self.goal_line(*begun), "goal not finished")
        self.assertEqual(self.goal_line(*begun, tested(19, "pass")), "goal 19.0m")

    def test_a_later_fail_build_or_push_reopens_the_clock(self):
        done = (labelled(1), dispatched(2), turn(0, 3, pending=1), opened(10), reviewed(13, "pass", 0))
        for later in (reviewed(15, "fail", 1), dispatched(15), opened(15)):
            with self.subTest(event=later["event"]):
                self.assertEqual(self.goal_line(*done, later), "goal not finished")

    def test_a_change_asked_for_at_ready_reopens_the_clock_and_the_owners_delay_is_left_out(self):
        self.assertEqual(self.goal_line(
            labelled(1), dispatched(2), turn(0, 3, pending=1), opened(10), dispatched(11, "review"),
            turn(10, 12, pending=1, owner=False), reviewed(20, "pass", 0), turn(20, 21, owner=False),
            dispatched(142), turn(141, 143, pending=1), opened(150), dispatched(151, "review"),
            turn(150, 152, pending=1, owner=False), reviewed(155, "pass", 0)), "goal 35.0m")


class NotRecordedTest(GoalClockTest):
    REST = (opened(10), dispatched(11, "review"), reviewed(13, "pass", 0))

    def test_a_goal_never_labelled_or_labelled_after_its_dispatch_has_no_start(self):
        no_start = "goal not recorded: no start"
        self.assertEqual(self.goal_line(dispatched(2), turn(0, 3, pending=1), *self.REST), no_start)
        self.assertEqual(self.goal_line(dispatched(2), labelled(2.5), turn(0, 3, pending=1), *self.REST), no_start)

    def test_a_goal_labelled_outside_a_claude_session_has_no_start(self):
        self.assertEqual(self.goal_line(labelled(1, session=None), dispatched(2), *self.REST),
                         "goal not recorded: no start")

    def test_a_goal_handed_to_another_session_is_never_a_number(self):
        for kind in ("build", "review"):
            with self.subTest(dispatched=kind):
                self.assertEqual(self.goal_line(
                    labelled(1), dispatched(2, orchestrator="orchestrator-2" if kind == "build" else ORCHESTRATOR),
                    turn(0, 3, pending=1), opened(10), dispatched(11, "review", orchestrator="orchestrator-2"),
                    reviewed(13, "pass", 0)), "goal not recorded: changed session")

    def test_a_missing_turn_is_said_and_not_guessed(self):
        missing = "goal not recorded: a turn is missing"
        unknown_start = dict(turn(0, 3, pending=1), began=None, owner=None)
        unknown_next = dict(turn(5, 6, pending=1), began=None, owner=None)
        cases = {"the turn that named the goal never ended": [],
                 "it was interrupted, and a later one ended": [turn(4, 5, pending=1)],
                 "its start was not recorded": [unknown_start],
                 "the turn after a wait was not recorded": [turn(0, 3), unknown_next],
                 "a wait is still open": [turn(0, 3)]}
        for case, turns in cases.items():
            with self.subTest(case):
                self.assertEqual(self.goal_line(labelled(1), dispatched(2), *turns, *self.REST), missing)

    def test_a_wait_that_opened_after_the_goal_was_ready_does_not_matter(self):
        self.assertEqual(self.goal_line(labelled(1), dispatched(2), turn(0, 3, pending=1), *self.REST,
                                        turn(13, 14, owner=False)), "goal 13.0m")

    def test_a_slug_used_again_after_its_merge_does_not_take_the_first_goals_start(self):
        events = (labelled(1), dispatched(2), turn(0, 3, pending=1), *self.REST, merged(20), dispatched(30),
                  opened(40, number=8), reviewed(45, "pass", 0, number=8))
        self.assertEqual(self.after_block(events, 7)[0], "goal 13.0m")
        self.assertEqual(self.after_block(events, 8)[0], "goal not recorded: no start")


class GoalSummaryTest(GoalClockTest):
    def goal(self, minutes, number, ready=True):
        task = "task-%d" % number
        events = [labelled(1, task=task, session=task), dispatched(2, task=task, orchestrator=task),
                  turn(0, 3, pending=1, session=task), opened(4, number=number, task=task)]
        return events + [reviewed(minutes, "pass", 0, number=number)] * ready

    def summary(self, *events):
        return next(line for line in self.ledger(in_order(*events)).splitlines() if line.startswith("goals: "))

    def test_only_finished_recorded_goals_enter_the_median_and_the_counts(self):
        self.assertEqual(self.summary(*self.goal(18, 1), *self.goal(20, 2), *self.goal(45, 3), *self.goal(50, 4),
                                      *self.goal(0, 5, ready=False), opened(5, number=6, task="old")),
                         "goals: median 32.5m of 4 · 2 within 20m · 3 within 45m · 1 not recorded · 1 not finished")

    def test_with_none_finished_and_recorded_there_is_no_median(self):
        self.assertEqual(self.summary(opened(5), *self.goal(0, 5, ready=False)),
                         "goals: none finished and recorded · 1 not recorded · 1 not finished")


class StepsTest(GoalClockTest):
    def test_plan_ci_and_gaps_are_shown_and_owner_waits_are_in_neither_plan_nor_gaps(self):
        lines = self.after_block([
            labelled(1), turn(0, 5), dispatched(112), turn(105, 113, pending=1), opened(120), dispatched(122, "review"),
            reviewed(126, "pass", 0), dict(merged(140), ci_started=START + 121 * 60, ci_seconds=180)])
        self.assertEqual(lines[:2], ["goal 26.0m", "plan 12.0m · CI 3.0m · gaps 1.0m"])

    def test_what_was_never_recorded_shows_a_dash(self):
        self.assertEqual(self.after_block([dispatched(0), opened(10)]),
                         ["goal not recorded: no start", "plan - · CI - · gaps -"])

    def test_a_build_is_split_into_claude_and_commands(self):
        lines = self.after_block([
            dispatched(0, task_id="b1"), worker_started(0, "w", "b1"), worker_turn(0, 4, 1, "w", "b1", pending=1),
            opened(9), worker_turn(5, 9.5, 2, "w", "b1")])
        self.assertEqual(lines[2], "Claude / commands and checks: build 3.0m / 6.0m")

    def test_a_turn_that_ended_twice_is_counted_once(self):
        lines = self.after_block([
            dispatched(0, task_id="b1"), worker_started(0, "w", "b1"), opened(9), worker_turn(0, 9.5, 3, "w", "b1"),
            worker_turn(0, 10, 3.5, "w", "b1")])
        self.assertEqual(lines[2], "Claude / commands and checks: build 3.5m / 5.5m")

    def test_a_worker_that_died_leaves_its_step_without_a_split(self):
        lines = self.after_block([
            dispatched(0, task_id="b1"), worker_started(0, "w", "b1"), worker_turn(0, 4, 1, "w", "b1", pending=1),
            opened(9)])
        self.assertEqual(len(lines), 2, lines)

    def test_a_fix_round_in_the_same_session_does_not_count_the_first_build_again(self):
        lines = self.after_block([
            dispatched(0, task_id="b1"), worker_started(0, "w", "b1"), opened(9), worker_turn(0, 9.5, 5, "w", "b1"),
            dispatched(10, "review", task_id="r1"), worker_started(10, "r", "r1"), reviewed(14, "fail", 2),
            worker_turn(10, 14.5, 3, "r", "r1"), dispatched(15, task_id="b2"),
            worker_started(15, "w", "b2", source="resume"), opened(19), worker_turn(15, 19.5, 1, "w", "b2")])
        self.assertEqual(lines[2], "Claude / commands and checks: build 5.0m / 4.0m · fix 1.0m / 3.0m · "
                                   "review 3.0m / 1.0m")

    def test_an_orchestrator_turn_that_ended_inside_the_worktree_is_not_the_builders(self):
        lines = self.after_block([
            dispatched(0, task_id="b1"), worker_started(0, "w", "b1"), worker_turn(1, 5, 4, ORCHESTRATOR, "b1"),
            opened(9), worker_turn(0, 9.5, 3, "w", "b1")])
        self.assertEqual(lines[2], "Claude / commands and checks: build 3.0m / 6.0m")

    def test_the_runs_suede_started_are_totalled_with_their_wait_apart(self):
        run = dict(project="demo", task="list")
        lines = self.after_block([
            dispatched(0), at(3, "check_run", command="test_scoped", seconds=60, waited=0, **run), opened(10),
            at(9, "check_run", command="test_all", seconds=180, waited=120, **run)])
        self.assertEqual(lines[2], "tests and builds Suede ran 2: 4.0m, after waiting 2.0m for a turn")


class TablesTest(GoalClockTest):
    def table(self, output, heading):
        lines = output.splitlines()
        start = next(index for index, line in enumerate(lines) if line.startswith(heading))
        rows = []
        for line in lines[start + 1:]:
            if not line.startswith("  "):
                break
            rows.append(line.strip())
        return rows

    def test_old_prs_show_their_stage_times_and_a_dash_for_what_was_never_recorded(self):
        output = self.ledger([dispatched(0), opened(10), dispatched(11, "review"), reviewed(13, "pass", 0), merged(40)])
        expected = ("1 goal merged · goal - · plan - · build 10.0m (1) · fix - · review 2.0m (1) · test - · CI - · "
                    "gaps - · merge wait 27.0m (1)")
        weeks = self.table(output, "by week")
        self.assertEqual(len(weeks), 1)
        self.assertRegex(weeks[0], r"^week of \d{4}-\d\d-\d\d · ")
        self.assertTrue(weeks[0].endswith(expected), weeks[0])
        self.assertEqual(self.table(output, "by project"), ["demo · " + expected])
        self.assertIn("steps can overlap", output)

    def test_each_week_is_a_row_and_open_prs_are_in_none(self):
        output = self.ledger([dispatched(-8 * 1440), opened(-8 * 1440 + 4), merged(-8 * 1440 + 20),
                              dispatched(0, task="b"), opened(6, number=8, task="b"), merged(20, number=8),
                              dispatched(0, task="c"), opened(90, number=9, task="c")])
        weeks = self.table(output, "by week")
        self.assertEqual([row.split(" · ")[1] for row in weeks], ["1 goal merged", "1 goal merged"])
        self.assertIn("2 goals merged · goal - · plan - · build 5.0m (2)", self.table(output, "by project")[0])

    def test_with_nothing_merged_there_is_no_table(self):
        self.assertNotIn("by week", self.ledger([dispatched(0), opened(10)]))


class DispatchRecordTest(test_ledger.ScratchRepo):
    def test_a_dispatch_records_the_orchestrators_session(self):
        with mock.patch.dict("os.environ", CLAUDE_CODE_SESSION_ID=ORCHESTRATOR, SUEDE_ACTS_AS="suede"), \
                fake_github.says(), mock.patch.object(lib, "log_event") as log:
            output_of(cli.cmd_dispatch, types.SimpleNamespace(
                repo=self.repo, task="repair", tier="R1", size="S", brief=self.brief, role="build", cloud=False,
                force=False, final=False, fixes=None, issue=None, fix_round=False))
        self.assertEqual(log.call_args.kwargs["orchestrator"], ORCHESTRATOR)
