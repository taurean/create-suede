import contextlib
import io
import unittest
from unittest import mock

from suede import cli, lib


def build(project, tier, size, minutes, **fields):
    return dict({"project": project, "task": "t", "role": "build", "tier": tier, "size": size,
                 "started": 600, "pr_opened": 600 + int(minutes * 60)}, **fields)


def history(*groups):
    """groups of (project, tier, size, [minutes, ...], extra fields)."""
    tasks = {}
    for project, tier, size, durations, fields in groups:
        for minutes in durations:
            tasks["%s-%d" % (project, len(tasks))] = build(project, tier, size, minutes, **fields)
    lib.write_state("tasks", tasks)


class EstimateTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(lib.write_state, "tasks", {})

    def test_a_project_with_its_own_history_is_estimated_from_it_not_a_cross_project_blend(self):
        history(("trail-log", "R0", "L", [30, 32, 34, 35, 35, 35, 36, 36, 37, 38, 40, 33, 34, 36, 35], {}),
                ("acorn", "R0", "L", [8] * 20, {}),
                ("acorn", "R1", "L", [7, 8, 9], {}))
        self.assertEqual(cli.estimate_minutes("trail-log", "R0", "L"),
                         {"minutes": 35, "basis": "median of 15 trail-log R0/L tasks"})

    def test_a_projects_first_task_falls_back_to_tier_and_size_across_projects(self):
        history(("acorn", "R1", "S", [4, 5, 6], {}),
                ("kettle", "R1", "S", [7, 8, 9], {}),
                ("kettle", "R1", "M", [40, 50, 60], {}))
        self.assertEqual(cli.estimate_minutes("newcomer", "R1", "S"),
                         {"minutes": 6, "basis": "median of 6 R1/S tasks"})

    def test_two_project_samples_are_too_few_to_stand_on_their_own(self):
        history(("newcomer", "R1", "S", [30, 30], {}),
                ("acorn", "R1", "S", [5, 5, 5], {}))
        self.assertEqual(cli.estimate_minutes("newcomer", "R1", "S"),
                         {"minutes": 5, "basis": "median of 5 R1/S tasks"})

    def test_without_tier_history_the_size_alone_is_the_pool(self):
        history(("acorn", "R2", "S", [3, 4], {}),
                ("kettle", "R0", "S", [10, 12], {}))
        self.assertEqual(cli.estimate_minutes("newcomer", "R1", "S"),
                         {"minutes": 7, "basis": "median of 4 S tasks"})

    def test_with_no_usable_history_the_seed_guess_stands(self):
        self.assertEqual(cli.estimate_minutes("newcomer", "R1", "M"),
                         {"minutes": cli.SEED_MINUTES["M"], "basis": "uncalibrated starting guess"})

    def test_near_instant_test_tasks_do_not_drag_other_projects_estimates_down(self):
        history(("demo-scratch", "R1", "S", [0, 0.5, 1, 1.9], {}),
                ("acorn", "R1", "S", [5, 6, 7], {}))
        self.assertEqual(cli.estimate_minutes("kettle", "R1", "S"),
                         {"minutes": 6, "basis": "median of 3 R1/S tasks"})

    def test_a_redispatch_onto_an_open_pr_is_not_a_sample(self):
        history(("acorn", "R1", "S", [5, 6, 7], {}),
                ("acorn", "R1", "S", [3, 3, 3, 3], {"increment": 2}))
        self.assertEqual(cli.estimate_minutes("acorn", "R1", "S"),
                         {"minutes": 6, "basis": "median of 3 acorn R1/S tasks"})

    def test_fix_rounds_and_reviews_are_not_samples(self):
        history(("acorn", "R1", "S", [5, 6, 7], {}),
                ("acorn", "R1", "S", [20, 20, 20], {"fix_round": True}),
                ("acorn", "R1", "S", [20, 20, 20], {"role": "review"}),
                ("acorn", "R1", "S", [20, 20, 20], {"role": "test"}))
        self.assertEqual(cli.estimate_minutes("acorn", "R1", "S"),
                         {"minutes": 6, "basis": "median of 3 acorn R1/S tasks"})

    def test_old_t1_tasks_count_toward_r1(self):
        history(("demo", "T1", "M", [10, 20, 30], {}),
                ("demo", "R0", "M", [100, 110, 120], {}))
        self.assertEqual(cli.estimate_minutes("demo", "R1", "M"),
                         {"minutes": 20, "basis": "median of 3 demo R1/M tasks"})

    def test_the_estimate_command_takes_a_registered_project_name(self):
        history(("trail-log", "R0", "L", [33, 35, 37], {}))
        printed = io.StringIO()
        with mock.patch.object(cli, "project_repo", return_value="/code/trail-log") as named, \
                mock.patch.object(lib, "project_name", return_value="trail-log"), \
                contextlib.redirect_stdout(printed):
            cli.main(["estimate", "--project", "trail-log", "--tier", "R0", "--size", "L"])
        named.assert_called_once_with("trail-log")
        self.assertEqual(printed.getvalue(), "about 35 minutes (median of 3 trail-log R0/L tasks)\n")


if __name__ == "__main__":
    unittest.main()
