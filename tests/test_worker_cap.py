from suede import lib
from tests.test_dispatch_from_origin import OriginMovesOn


class WorkerCapTest(OriginMovesOn):
    def run_workers(self, count):
        for number in range(1, count + 1):
            self.record("demo-busy%d-1" % number, task="busy%d" % number, status="running")

    def test_an_eighth_worker_starts_while_seven_are_running(self):
        self.run_workers(7)
        self.dispatch_fresh()
        self.assertEqual(len(self.claude_calls()), 1)
        self.assertIn("fresh", [task["task"] for task in lib.read_state("tasks").values()])

    def test_a_ninth_worker_is_refused_while_eight_are_running(self):
        self.run_workers(8)
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch_fresh()
        self.assertIn("8 workers already running", str(stopped.exception))
        self.assertIn("the cap is 8", str(stopped.exception))

    def test_force_starts_a_ninth_worker_while_eight_are_running(self):
        self.run_workers(8)
        self.dispatch_fresh(force=True)
        self.assertEqual(len(self.claude_calls()), 1)
