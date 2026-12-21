import os
import unittest

from tests import scope

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRODUCT = "plugin/scripts/suede/"
EVERY_FILE = scope.test_files(ROOT)


class ScopeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scope.graph(ROOT)

    def files(self, *changed):
        return scope.affected(ROOT, changed).files

    def test_a_test_file_nothing_imports_runs_alone(self):
        self.assertEqual(self.files("tests/test_estimate.py"), ["tests/test_estimate.py"])

    def test_a_test_file_that_others_import_runs_with_them(self):
        self.assertEqual(self.files("tests/test_hooks.py"), [
            "tests/test_hooks.py", "tests/test_scoped_tests_dedupe.py", "tests/test_worker_prompts.py"])

    def test_a_module_runs_the_files_that_reach_it_through_other_modules(self):
        # test_budgets imports only test_checks_and_gate, and that imports gate.
        chosen = self.files(PRODUCT + "ledger.py")
        self.assertIn("tests/test_ledger.py", chosen)
        self.assertIn("tests/test_issues.py", chosen)
        self.assertNotIn("tests/test_skills.py", chosen)

    def test_a_module_reached_only_by_starting_a_script_runs_the_files_that_start_it(self):
        chosen = self.files(PRODUCT + "verify.py")
        for name in ("test_hooks", "test_scoped_tests_dedupe", "test_worker_prompts"):
            self.assertIn("tests/%s.py" % name, chosen)
        self.assertLess(len(chosen), len(EVERY_FILE))
        self.assertIn("tests/test_sandboxed.py", self.files(PRODUCT + "sim.py"))

    def test_everything_runs_for_what_every_test_depends_on_and_says_which_file_it_was(self):
        for path in ("tests/__init__.py", "tests/run.py", "tests/copies.py", "tests/slow.py",
                     PRODUCT + "lib.py", PRODUCT + "guard.py", "plugin/hooks/hooks.json", "bin/suede"):
            with self.subTest(path=path):
                chosen = scope.affected(ROOT, ["tests/test_estimate.py", path])
                self.assertEqual(chosen.files, EVERY_FILE)
                self.assertIn(path, chosen.because)

    def test_everything_runs_for_a_file_no_test_is_known_to_use(self):
        for path in ("policy/tests.md", "suede.json", "plugin/skills/retro/SKILL.md", PRODUCT + "removed_module.py"):
            with self.subTest(path=path):
                self.assertEqual(self.files(path), EVERY_FILE)

    def test_a_deleted_test_file_is_not_run_but_the_files_that_still_import_it_are(self):
        self.assertEqual(self.files("tests/test_that_was_deleted.py", "tests/test_estimate.py"),
                         ["tests/test_estimate.py"])
        self.assertEqual(self.files("tests/test_that_was_deleted.py"), [])


if __name__ == "__main__":
    unittest.main()
