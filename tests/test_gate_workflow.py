import json
import os
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from unittest import mock

from suede import cli, github
from tests.test_increments import git, output_of

HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(HOME, "templates", "suede-gate.yml")


def workflow_script():
    """The Python the workflow's one step runs, as GitHub hands it to `python3`."""
    with open(TEMPLATE) as handle:
        lines = handle.read().splitlines()
    start = next(index for index, line in enumerate(lines) if line.strip() == "run: |") + 1
    return textwrap.dedent("\n".join(lines[start:])) + "\n"


class GateWorkflowTest(unittest.TestCase):
    """The workflow run on a merged PR #12, with `gh` faked: it serves the head's combined status and logs calls."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = temp.name
        self.log = os.path.join(self.dir, "gh.log")
        self.status = os.path.join(self.dir, "status.json")
        bin_dir = os.path.join(self.dir, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "gh"), "w") as handle:
            handle.write("#!%s\nimport json, sys\nopen(%r, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                         "if sys.argv[1] == 'api':\n"
                         "    if not __import__('os').path.exists(%r): sys.exit('HTTP 502')\n"
                         "    print(open(%r).read())\n" % (sys.executable, self.log, self.status, self.status))
        os.chmod(os.path.join(bin_dir, "gh"), 0o755)
        self.script = os.path.join(self.dir, "gate.py")
        with open(self.script, "w") as handle:
            handle.write(workflow_script())
        self.env = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ["PATH"], REPO="o/demo", PR_NUMBER="12",
                        PR_URL="https://github.com/o/demo/pull/12", HEAD_SHA="ab12cd34" * 5)

    def merged_with(self, statuses):
        """Runs the workflow's step for a head with `statuses` (None: GitHub cannot be read); returns (exit code,
        the issue-create calls)."""
        if statuses is not None:
            with open(self.status, "w") as handle:
                json.dump({"state": "pending", "statuses": statuses}, handle)
        run = subprocess.run([sys.executable, "-I", self.script], env=self.env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, universal_newlines=True)
        with open(self.log) as handle:
            calls = [json.loads(line) for line in handle]
        return run.returncode, [call for call in calls if call[:2] == ["issue", "create"]]

    def test_a_merge_after_the_gate_passed_opens_no_issue(self):
        code, issues = self.merged_with([{"context": "suede-ci", "state": "success"},
                                         {"context": "suede/gate", "state": "success"}])
        self.assertEqual((code, issues), (0, []))

    def test_a_web_merge_with_the_gate_still_pending_fails_and_opens_an_issue_linking_the_pr(self):
        code, issues = self.merged_with([{"context": "suede/gate", "state": "pending"},
                                         {"context": "suede-ci", "state": "success"}])
        self.assertEqual(code, 1)
        (issue,) = issues
        self.assertEqual(issue[issue.index("--title") + 1], "Merged outside the Suede gate: #12")
        self.assertEqual(issue[issue.index("--repo") + 1], "o/demo")
        self.assertIn("https://github.com/o/demo/pull/12", issue[issue.index("--body") + 1])

    def test_a_web_merge_on_a_head_suede_pr_never_marked_opens_an_issue(self):
        code, issues = self.merged_with([{"context": "suede-ci", "state": "success"}])
        self.assertEqual((code, len(issues)), (1, 1))

    def test_a_success_from_another_tool_with_a_similar_name_does_not_count(self):
        code, issues = self.merged_with([{"context": "suede/gate-preview", "state": "success"}])
        self.assertEqual((code, len(issues)), (1, 1))

    def test_when_the_statuses_cannot_be_read_the_run_fails_without_an_issue(self):
        code, issues = self.merged_with(None)
        self.assertEqual((code, issues), (1, []))


class InstalledWorkflowTest(unittest.TestCase):
    def test_the_workflow_has_the_name_suede_leaves_out_of_ci(self):
        with open(TEMPLATE) as template:
            self.assertIn("name: %s" % github.GATE_WORKFLOW, template.read().splitlines())

    def test_suede_home_runs_the_same_workflow_suede_init_installs(self):
        with open(TEMPLATE) as template, open(os.path.join(HOME, ".github", "workflows", "suede-gate.yml")) as own:
            self.assertEqual(own.read(), template.read())

    def test_suede_init_installs_the_gate_workflow(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        project = os.path.join(temp.name, "project")
        git(temp.name, "init", "-q", project)
        git(project, "remote", "add", "origin", "https://github.com/o/project.git")
        with mock.patch.object(cli, "register_project"):
            output_of(cli.cmd_init, types.SimpleNamespace(path=project, cloud=False, keep_existing=False, hooks_only=False))
        with open(TEMPLATE) as template, open(os.path.join(project, ".github", "workflows", "suede-gate.yml")) as got:
            self.assertEqual(got.read(), template.read())

    def test_suede_init_for_cloud_sessions_finds_every_template_it_copies(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        project = os.path.join(temp.name, "project")
        git(temp.name, "init", "-q", project)
        git(project, "remote", "add", "origin", "https://github.com/o/project.git")
        with mock.patch.object(cli, "register_project"):
            output_of(cli.cmd_init, types.SimpleNamespace(path=project, cloud=True, keep_existing=False, hooks_only=False))
        for path in (".github/workflows/suede-ci.yml", ".claude/settings.json"):
            self.assertTrue(os.path.isfile(os.path.join(project, path)), path)


if __name__ == "__main__":
    unittest.main()
