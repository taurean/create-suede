import json
import os
import shutil
import subprocess
import tempfile
import unittest

from tests.slow import slow

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
PLUGIN = os.path.join(ROOT, "plugin")
PANE_TESTS = os.path.join(ROOT, "tests", "brief_pane")
FIXTURE = os.path.join(PANE_TESTS, "fixtures", "parcel-shelf-label-printer.md")


def run(*args):
    return subprocess.run(["claude"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, timeout=600)


@unittest.skipUnless(shutil.which("claude"), "claude is not on PATH")
class BriefPaneTest(unittest.TestCase):
    @slow("runs the real `claude`; CI has none and skips it")
    def test_plugin_with_the_brief_pane_validates(self):
        proc = run("plugin", "validate", PLUGIN)
        self.assertEqual(proc.returncode, 0, proc.stdout)

    @slow("runs the real `claude`; CI has none and skips it")
    def test_brief_pane_scenarios_pass_against_the_engine(self):
        # The pane's tests and fixture stay out of plugin/, which install copies; they join a scratch copy.
        with tempfile.TemporaryDirectory() as scratch:
            plugin = os.path.join(scratch, "suede")
            shutil.copytree(PLUGIN, plugin, ignore=shutil.ignore_patterns("__pycache__"))
            hooks = os.path.join(plugin, "hooks")
            for name in ("brief-pane.test.tsx", "layout.ts"):
                shutil.copy(os.path.join(PANE_TESTS, name), hooks)
            with open(FIXTURE) as handle:
                fixture = handle.read()
            with open(os.path.join(hooks, "fixture.ts"), "w") as handle:
                handle.write("export const FIXTURE: string = %s\n" % json.dumps(fixture))
            proc = run("plugin", "test", plugin)
        self.assertEqual(proc.returncode, 0, proc.stdout)


if __name__ == "__main__":
    unittest.main()
