import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest import mock

from suede import cli, lib

# Where the real `rex` would hang, the fake one exits with this code and `rex_mode` ends the call as timed out.
HANGS = 99

# `-IS` starts Python without the `site` module, which the fake does not need.
FAKE_REX = "#!%s -IS" % sys.executable + "\nHANGS = %d" % HANGS + r'''
import json, os, shlex, sys

args = sys.argv[1:]
with open(os.environ["REX_LOG"], "a") as log:
    log.write(shlex.join(args) + "\n")
mode = os.environ.get("REX_MODE", "")
if mode == "down":
    sys.exit("Error: connecting to Rex server unix:///x/server.sock: dial unix /x/server.sock: connect: "
             "no such file or directory")
if mode == "hangs":
    sys.exit(HANGS)
if mode == "broken":
    sys.exit("Error: boom")
if mode == "reshaped":
    print("[]")
    sys.exit()
if mode == "text":
    print("sessions: 1")
    sys.exit()
assert args[:2] == ["--autostart=false", "--timeout=3s"], args
command = args[2:]
if mode == "session-rename-fails" and command[:2] == ["session", "rename"]:
    sys.exit("Error: unknown flag for session rename")
if mode == "session-rename-hangs" and command[:2] == ["session", "rename"]:
    sys.exit(HANGS)
state_file = os.environ["REX_STATE"]
state = json.load(open(state_file))


def blocks(window):
    return [block["block_id"] for layer in window["layers"] for block in layer["blocks"]]


def session(target):
    return next(s for s in state["sessions"]
                if target == s["session_id"] or any(target in blocks(w) for w in s["windows"]))


output = {}
if command == ["ls", "--json"]:
    output = {"sessions": [{"session_id": s["session_id"], "label": s["label"]} for s in state["sessions"]]}
elif command[:2] == ["session", "inspect"] and command[3:] == ["--json"]:
    output = session(command[2])
elif command[:3] == ["window", "rename", "-s"] and len(command) == 6:
    window = next(w for w in session(command[3])["windows"] if w["window_id"] == command[4])
    window["label"] = command[5]
elif command[:2] == ["session", "rename"] and len(command) == 4:
    session(command[2])["label"] = command[3]
else:
    sys.exit("Error: fake rex does not know %s" % command)
json.dump(state, open(state_file, "w"))
print(json.dumps(output))
'''

HERE = "block:here"
UNNAMED_TAB = "window:e0f5e4bc-7d21-4c8e-9a3f-5b6c1d2e8f90"


def tab(label, *block_ids):
    """A tab the owner named `label`, or with no name, the label Rex makes from the window's ID, as live Rex reports it."""
    window_id = UNNAMED_TAB if label is None else "window:%s" % uuid.uuid5(uuid.NAMESPACE_URL, label)
    return {"window_id": window_id, "label": label or "Window e0f5e4bc",
            "layers": [{"blocks": [{"block_id": block_id, "label": "zsh"} for block_id in block_ids or ("block:x",)]}]}


def session(label, *windows, session_id=None):
    return {"session_id": session_id or "session:%s" % (label or "unlabelled"), "label": label,
            "windows": list(windows)}


class RexLabelTest(unittest.TestCase):
    """The orchestrator's terminal is block `block:here`; the fake `rex` keeps the owner's Rex in a JSON file."""

    def setUp(self):
        tools = tempfile.TemporaryDirectory()
        self.addCleanup(tools.cleanup)
        self.rex_log = os.path.join(tools.name, "rex.log")
        self.rex_state = os.path.join(tools.name, "rex.json")
        self.rex_bin = os.path.join(tools.name, "rexbin")
        os.makedirs(self.rex_bin)
        with open(os.path.join(self.rex_bin, "rex"), "w") as handle:
            handle.write(FAKE_REX)
        os.chmod(os.path.join(self.rex_bin, "rex"), 0o755)
        env = mock.patch.dict(os.environ, {"PATH": self.rex_bin + os.pathsep + os.environ["PATH"],
                                           "REX_BLOCK": HERE, "REX_LOG": self.rex_log,
                                           "REX_STATE": self.rex_state, "REX_MODE": ""})
        env.start()
        self.addCleanup(env.stop)

    def rex_has(self, *sessions):
        with open(self.rex_state, "w") as handle:
            json.dump({"sessions": list(sessions)}, handle)

    def rex_sessions(self):
        with open(self.rex_state) as handle:
            return json.load(handle)["sessions"]

    def labels(self):
        return [(s["label"], [w["label"] for w in s["windows"]]) for s in self.rex_sessions()]

    def rex_calls(self):
        if not os.path.exists(self.rex_log):
            return []
        with open(self.rex_log) as handle:
            calls = [shlex.split(line) for line in handle.read().splitlines()]
        os.remove(self.rex_log)
        return [shlex.join(call[2:]) for call in calls]

    def rex_label(self, project="acorn", task="deploy-button"):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            cli.main(["rex-label", "--project", project, "--task", task])
        lines = printed.getvalue().splitlines()
        self.assertEqual(len(lines), 1, printed.getvalue())
        self.assertTrue(lines[0].startswith("Rex: "), lines[0])
        return lines[0]


class LabelsTest(RexLabelTest):
    def test_a_new_tab_in_suede_home_with_rexs_default_label_is_named_after_the_goal(self):
        self.rex_has(session("suede-home", tab("notes"), tab(None, HERE)))
        line = self.rex_label(project="suede-home", task="rex-default-label")
        self.assertEqual(self.labels(), [("suede-home", ["notes", "rex-default-label"])])
        self.assertEqual(line, "Rex: tab named `rex-default-label`; session `suede-home` already labelled, left alone")

    def test_a_new_tab_in_the_owners_acorn_session_is_named_after_the_task_and_acorn_keeps_its_name(self):
        self.rex_has(session("Acorn", tab("notes"), tab(None, HERE)))
        line = self.rex_label()
        self.assertEqual(self.rex_calls(), [
            "session inspect block:here --json",
            "window rename -s session:Acorn %s deploy-button" % UNNAMED_TAB,
        ])
        self.assertEqual(self.labels(), [("Acorn", ["notes", "deploy-button"])])
        self.assertEqual(line, "Rex: tab named `deploy-button`; session `Acorn` already labelled, left alone")

    def test_the_owners_spelling_of_the_project_is_kept_and_no_second_session_appears(self):
        self.rex_has(session("TrailLog", tab(None, HERE)))
        self.rex_label(project="trail-log")
        self.assertEqual(self.rex_calls(), [
            "session inspect block:here --json",
            "window rename -s session:TrailLog %s deploy-button" % UNNAMED_TAB,
        ])
        self.assertEqual(self.labels(), [("TrailLog", ["deploy-button"])])

    def test_a_brand_new_session_is_named_after_the_project_when_no_session_is(self):
        self.rex_has(session("home", tab("mail")), session(None, tab(None, HERE)))
        line = self.rex_label()
        self.assertEqual(self.rex_calls(), [
            "session inspect block:here --json",
            "ls --json",
            "window rename -s session:unlabelled %s deploy-button" % UNNAMED_TAB,
            "session rename session:unlabelled acorn",
        ])
        self.assertEqual(self.labels(), [("home", ["mail"]), ("acorn", ["deploy-button"])])
        self.assertEqual(line, "Rex: tab named `deploy-button`; session named `acorn`")

    def test_an_unlabelled_session_stays_unlabelled_when_the_project_has_its_session_elsewhere(self):
        self.rex_has(session("Acorn", tab("notes")), session(None, tab(None, HERE)))
        line = self.rex_label()
        self.assertEqual(self.rex_calls(), [
            "session inspect block:here --json",
            "ls --json",
            "window rename -s session:unlabelled %s deploy-button" % UNNAMED_TAB,
        ])
        self.assertEqual(self.labels(), [("Acorn", ["notes"]), (None, ["deploy-button"])])
        self.assertEqual(line, "Rex: tab named `deploy-button`; `Acorn` is the project's session, "
                               "this tab stays where it was opened")

    def test_a_session_matching_only_loosely_still_counts_as_the_projects(self):
        self.rex_has(session("Trail Log", tab("notes")), session(None, tab(None, HERE)))
        line = self.rex_label(project="trail-log")
        self.assertEqual(self.labels(), [("Trail Log", ["notes"]), (None, ["deploy-button"])])
        self.assertIn("`Trail Log` is the project's session", line)

    def test_unlabelled_sessions_never_count_as_the_projects(self):
        self.rex_has(session(None, tab("notes"), session_id="session:other"), session(None, tab(None, HERE)))
        self.rex_label()
        self.assertEqual(self.labels(), [(None, ["notes"]), ("acorn", ["deploy-button"])])


class LeavesAloneTest(RexLabelTest):
    def test_tabs_the_owner_named_are_left_alone_even_when_they_start_with_window(self):
        for name in ("app store approval", "Window cleaner", "Window 0a1b2c3d"):
            self.rex_has(session("Acorn", tab(name, HERE)))
            line = self.rex_label()
            self.assertEqual(self.rex_calls(), ["session inspect block:here --json"])
            self.assertEqual(self.labels(), [("Acorn", [name])])
            self.assertEqual(line, "Rex: tab `%s` already labelled, left alone; "
                                   "session `Acorn` already labelled, left alone" % name)

    def test_a_tab_and_session_the_owner_named_are_left_alone(self):
        self.rex_has(session("home", tab("scratch", HERE)))
        line = self.rex_label()
        self.assertEqual(self.rex_calls(), ["session inspect block:here --json"])
        self.assertEqual(self.labels(), [("home", ["scratch"])])
        self.assertEqual(line, "Rex: tab `scratch` already labelled, left alone; "
                               "session `home` already labelled, left alone")

    def test_another_tab_with_the_tasks_name_keeps_this_tab_unlabelled(self):
        self.rex_has(session("Acorn", tab("Deploy Button"), tab(None, HERE)))
        line = self.rex_label()
        self.assertEqual(self.rex_calls(), ["session inspect block:here --json"])
        self.assertEqual(self.labels(), [("Acorn", ["Deploy Button", "Window e0f5e4bc"])])
        self.assertEqual(line, "Rex: tab `Deploy Button` already has this task, this tab left unlabelled; "
                               "session `Acorn` already labelled, left alone")

    def test_a_second_call_for_the_same_task_changes_nothing(self):
        self.rex_has(session(None, tab(None, HERE)))
        self.rex_label()
        self.rex_calls()
        line = self.rex_label()
        self.assertEqual(self.rex_calls(), ["session inspect block:here --json"])
        self.assertEqual(self.labels(), [("acorn", ["deploy-button"])])
        self.assertEqual(line, "Rex: tab `deploy-button` already labelled, left alone; "
                               "session `acorn` already labelled, left alone")

    def test_a_new_goal_in_the_same_session_keeps_the_first_tasks_tab_name(self):
        self.rex_has(session("Acorn", tab(None, HERE)))
        self.rex_label(task="deploy-button")
        self.rex_label(task="billing")
        self.assertEqual(self.labels(), [("Acorn", ["deploy-button"])])


class RexTroubleTest(RexLabelTest):
    def setUp(self):
        super().setUp()
        self.rex_has(session(None, tab(None, HERE)))

    @contextlib.contextmanager
    def rex_mode(self, mode):
        """Where `mode` makes `rex` hang, its process ends as one that ran out of time, without the wait."""
        real_run = subprocess.run

        def run(cmd, **kwargs):
            proc = real_run(cmd, **kwargs)
            if proc.returncode == HANGS:
                self.assertEqual(kwargs["timeout"], cli.REX_RUN_SECONDS)
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            return proc

        with mock.patch.dict(os.environ, {"REX_MODE": mode}), mock.patch.object(subprocess, "run", side_effect=run):
            yield

    def label_with_rex(self, mode):
        with self.rex_mode(mode):
            line = self.rex_label()
        self.assertEqual(len(self.rex_calls()), 1, "rex-label kept calling rex after it failed")
        self.assertEqual(self.labels(), [(None, ["Window e0f5e4bc"])])
        return line

    def test_outside_a_rex_terminal_nothing_is_called(self):
        with mock.patch.dict(os.environ):
            del os.environ["REX_BLOCK"]
            self.assertEqual(self.rex_label(), "Rex: not in a Rex terminal; nothing labelled")
        self.assertEqual(self.rex_calls(), [])

    def test_without_a_rex_command_nothing_is_labelled(self):
        with mock.patch.dict(os.environ, {"PATH": os.environ["PATH"].replace(self.rex_bin + os.pathsep, "")}):
            self.assertEqual(self.rex_label(), "Rex: no `rex` on PATH or in REX_BIN_DIR; nothing labelled")

    def test_the_rex_in_rex_bin_dir_is_used_when_it_is_not_on_path(self):
        with mock.patch.dict(os.environ, {"PATH": os.environ["PATH"].replace(self.rex_bin + os.pathsep, ""),
                                          "REX_BIN_DIR": self.rex_bin}):
            self.assertEqual(self.rex_label(), "Rex: tab named `deploy-button`; session named `acorn`")

    def test_rex_not_running_is_one_line_and_does_not_start_the_server(self):
        self.assertEqual(self.label_with_rex("down"), "Rex: not running; nothing labelled")

    def test_rex_hanging_times_out(self):
        self.assertEqual(self.label_with_rex("hangs"), "Rex: timed out; nothing labelled")

    def test_rex_failing_is_one_line(self):
        self.assertEqual(self.label_with_rex("broken"),
                         "Rex: `rex session inspect` failed: Error: boom; nothing labelled")

    def test_rex_json_of_another_shape_is_one_line(self):
        self.assertEqual(self.label_with_rex("reshaped"), "Rex: its JSON is not in the shape suede reads; nothing labelled")

    def test_rex_printing_text_instead_of_json_is_one_line(self):
        self.assertEqual(self.label_with_rex("text"), "Rex: `rex session inspect` printed no JSON; nothing labelled")

    def test_a_failed_session_rename_still_reports_the_tab_it_named(self):
        for mode, failure in (("session-rename-fails", "`rex session rename` failed: Error: unknown flag for session "
                                                       "rename"),
                              ("session-rename-hangs", "timed out")):
            self.rex_has(session(None, tab(None, HERE)))
            with self.rex_mode(mode):
                line = self.rex_label()
            self.assertEqual(line, "Rex: tab named `deploy-button`; session not labelled: %s" % failure)
            self.assertEqual(self.labels(), [(None, ["deploy-button"])])
            self.assertEqual(self.rex_calls()[-1], "session rename session:unlabelled acorn")

    def test_a_block_in_no_tab_of_its_session_is_one_line(self):
        self.rex_has(session(None, tab(None, "block:elsewhere"), session_id="session:x"))
        with mock.patch.dict(os.environ, {"REX_BLOCK": "session:x"}):
            line = self.rex_label()
        self.assertEqual(line, "Rex: this terminal's tab is not in `rex session inspect`; nothing labelled")
        self.assertEqual(self.labels(), [(None, ["Window e0f5e4bc"])])


class RealTimeoutTest(unittest.TestCase):
    def test_a_command_that_outlives_its_timeout_ends_with_exit_124(self):
        self.assertEqual(lib.run(["sleep", "60"], timeout=0.05), (124, "\ntimed out after 0.05s"))


class GoalStartedTest(RexLabelTest):
    def started(self, **env):
        with mock.patch.dict(os.environ, env), mock.patch.object(lib, "log_event") as log:
            self.rex_label()
        return log.call_args

    def test_naming_a_goal_records_its_start_in_rex_out_of_it_and_when_rex_fails(self):
        self.rex_has(session("Acorn", tab(None, HERE)))
        for env in ({}, {"REX_BLOCK": ""}, {"REX_MODE": "down"}, {"REX_MODE": "reshaped"}):
            with self.subTest(env):
                self.assertEqual(self.started(CLAUDE_CODE_SESSION_ID="orchestrator", **env),
                                 mock.call("goal_started", project="acorn", task="deploy-button",
                                           session="orchestrator"))


if __name__ == "__main__":
    unittest.main()
