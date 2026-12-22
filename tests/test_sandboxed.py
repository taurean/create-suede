import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from tests import IN_ROGUE_MODE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUEDE = os.path.join(ROOT, "bin", "suede")


class SandboxedRunTest(unittest.TestCase):
    """`suede` chained or piped in one Bash command misses the sandbox exclusion, so it cannot write ~/.suede."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.state = os.path.join(self.tmp, ".suede")
        os.makedirs(os.path.join(self.state, "state"))
        self.tasks = os.path.join(self.state, "state", "tasks.json")
        with open(self.tasks, "w") as handle:
            handle.write("{}")
        bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(bin_dir)
        self.started = os.path.join(self.tmp, "started.log")
        for program in ("claude", "gh"):
            path = os.path.join(bin_dir, program)
            with open(path, "w") as handle:
                handle.write('#!/bin/sh\necho "%s $*" >> "%s"\n' % (program, self.started))
            os.chmod(path, 0o755)
        self.path = bin_dir + os.pathsep + os.environ["PATH"]
        self.repo = os.path.join(self.tmp, "demo")
        for args in (["init", "--quiet", "--initial-branch=main", self.repo],
                     ["-C", self.repo, "remote", "add", "origin", "https://github.com/o/demo.git"],
                     ["-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet",
                      "--allow-empty", "-m", "first"]):
            subprocess.run(["git"] + args, check=True)

    def suede(self, *args, state=None, program=SUEDE):
        env = dict(os.environ, SUEDE_STATE_DIR=state or self.state, PATH=self.path)
        return subprocess.run([sys.executable, program] + list(args), cwd=self.repo, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)

    def read_only(self, *folders):
        for folder in folders:
            os.chmod(folder, stat.S_IRUSR | stat.S_IXUSR)
            self.addCleanup(os.chmod, folder, stat.S_IRWXU)

    def assert_told_it_is_sandboxed(self, run):
        self.assertNotEqual(run.returncode, 0)
        self.assertNotIn("Traceback", run.stderr)
        self.assertNotIn("no PR found", run.stderr)
        self.assertIn("running inside the sandbox", run.stderr)
        self.assertIn("as its own Bash command, with nothing before it and no `;`, `&&`, `|` or `2>&1`", run.stderr)
        self.assertFalse(os.path.exists(self.started), "nothing should have been started")

    def test_a_sandboxed_results_says_so_instead_of_no_pr_found(self):
        self.read_only(self.state)
        self.assert_told_it_is_sandboxed(self.suede("results", "--repo", self.repo, "--pr", "12"))

    @unittest.skipIf(IN_ROGUE_MODE, "in a rogue-mode session `dispatch` refuses before it looks at the sandbox")
    def test_a_sandboxed_dispatch_says_so_and_records_no_task(self):
        self.read_only(os.path.join(self.state, "state"), self.state)
        brief = os.path.join(self.tmp, "brief.md")
        with open(brief, "w") as handle:
            handle.write("# brief\n")
        run = self.suede("dispatch", "--repo", self.repo, "--task", "x", "--tier", "R2", "--size", "S", "--brief", brief)
        self.assert_told_it_is_sandboxed(run)
        with open(self.tasks) as handle:
            self.assertEqual(handle.read(), "{}")

    def test_a_state_folder_that_does_not_exist_yet_is_created(self):
        fresh = os.path.join(self.tmp, "fresh-home", ".suede")
        run = self.suede("estimate", "--repo", self.repo, "--tier", "R1", "--size", "S", state=fresh)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertNotIn("sandbox", run.stderr)
        self.assertTrue(os.path.isdir(fresh))

    def test_doctor_on_a_fresh_machine_runs_its_checks(self):
        locked_copy = os.path.join(self.tmp, "usr", "local", "suede")
        shutil.copytree(os.path.join(ROOT, "plugin", "scripts"), os.path.join(locked_copy, "scripts"))
        shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(locked_copy, "bin"))
        run = self.suede("doctor", state=os.path.join(self.tmp, "fresh-home", ".suede"),
                         program=os.path.join(locked_copy, "bin", "suede"))
        self.assertNotIn("sandbox", run.stderr)
        self.assertIn("plugin", run.stdout)
