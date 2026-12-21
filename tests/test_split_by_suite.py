import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Stands in for both test runners: notes how it was called, and fails when the project has a file `<its name>-fails`.
RUNNER = """#!%s
import os, sys
name = os.path.basename(sys.argv[0])
with open("calls", "a") as calls:
    calls.write(" ".join([name] + sys.argv[1:]) + "\\n")
sys.exit(3 if os.path.exists(name + "-fails") else 0)
""" % sys.executable


class SplitBySuiteTest(unittest.TestCase):
    """`test_scoped` in a scratch project whose two test runners only note what they were asked to run."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.project = scratch.name
        self.script = self.path(".suede/test-scoped.py")
        shutil.copy(os.path.join(ROOT, ".suede", "test-scoped.py"), self.script)
        for runner in ("tests/run.py", "node_modules/.bin/vitest"):
            with open(self.path(runner), "w") as handle:
                handle.write(RUNNER)
            os.chmod(self.path(runner), 0o755)

    def path(self, name):
        full = os.path.join(self.project, name)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        return full

    def scoped(self, *changed):
        """The exit code of the scoped run, and what it started."""
        code = subprocess.run([sys.executable, self.script] + list(changed), cwd=self.project).returncode
        with open(self.path("calls")) as handle:
            return code, handle.read().splitlines()

    def test_a_change_to_the_package_runs_only_vitest(self):
        self.assertEqual(self.scoped("src/versioning.ts", "package.json"),
                         (0, ["vitest related --run --passWithNoTests src/versioning.ts package.json"]))

    def test_a_change_to_suedes_own_files_runs_only_the_python_tests(self):
        changed = ["bin/suede", "machine/user-claude.md", "plugin/hooks/brief.ts", "policy/tests.md",
                   "templates/ci.yml", "tests/test_estimate.py", ".claude-plugin/marketplace.json", "IMPOSSIBLE.md",
                   ".suede/checks.py", ".github/workflows/ci.yml", "suede.json"]
        self.assertEqual(self.scoped(*changed), (0, ["run.py --changed " + " ".join(changed)]))

    def test_a_change_to_the_packages_own_bin_folder_is_the_packages(self):
        self.assertEqual(self.scoped("src/bin/suede.ts"),
                         (0, ["vitest related --run --passWithNoTests src/bin/suede.ts"]))

    def test_a_change_to_both_runs_both_and_a_failure_of_either_fails(self):
        both = ["run.py --changed tests/test_estimate.py", "vitest related --run --passWithNoTests src/versioning.ts"]
        for failing in ("run.py", "vitest"):
            with self.subTest(failing=failing):
                marker = self.path(failing + "-fails")
                open(marker, "w").close()
                code, calls = self.scoped("src/versioning.ts", "tests/test_estimate.py")
                self.assertEqual((code, calls), (1, both))
                os.remove(marker)
                os.remove(self.path("calls"))


if __name__ == "__main__":
    unittest.main()
