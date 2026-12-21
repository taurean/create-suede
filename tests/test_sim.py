import contextlib
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from suede import cli, sim
from tests.copies import built, copy_into
from tests.slow import slow

REAL_RUN = subprocess.run


class FakeXcode:
    """Answers `xcrun simctl` and `xcodebuild`: logs each call and keeps the Simulator devices in `state`."""

    def __init__(self):
        self.calls = []
        self.state = {}

    def run(self, cmd, **kwargs):
        """Takes the place of `subprocess.run`; every other command, such as git, runs for real."""
        plan = None
        words = cmd
        if cmd[0] == "env":
            plan, words = cmd[1].split("=", 1)[1], cmd[2:]
        if words[0] not in ("xcrun", "xcodebuild"):
            return REAL_RUN(cmd, **kwargs)
        self.calls.append(" ".join(words))
        out, err, code = io.StringIO(), "", 0
        with contextlib.redirect_stdout(out):
            try:
                if words[0] == "xcodebuild":
                    self.xcodebuild(words[1:], plan)
                else:
                    self.simctl(words[2:])
            except SystemExit as stopped:
                code = stopped.code
        if isinstance(code, str):
            code, err = 1, code + "\n"
        if kwargs["stderr"] == subprocess.STDOUT:
            return subprocess.CompletedProcess(cmd, code, out.getvalue() + err)
        return subprocess.CompletedProcess(cmd, code, out.getvalue(), err)

    def device(self, udid):
        found = [d for d in self.state["devices"] if d["udid"] == udid]
        if not found:
            sys.exit("Invalid device: %s" % udid)
        return found[0]

    def xcodebuild(self, args, plan):
        if "-list" in args:
            print(json.dumps({"project": {"name": "App", "schemes": self.state["schemes"]}}))
        elif "test" in args:
            self.drive(plan)
        else:
            derived = args[args.index("-derivedDataPath") + 1]
            app = os.path.join(derived, "Build", "Products", "Debug-iphonesimulator", "App.app")
            os.makedirs(app, exist_ok=True)
            with open(os.path.join(app, "Info.plist"), "wb") as handle:
                plistlib.dump({"CFBundleIdentifier": "com.example.app"}, handle)
            print("** BUILD SUCCEEDED **")

    def drive(self, path):
        """Stands in for Driver.swift: taps and finds only what `state["screen"]` lists."""
        if self.state.get("driver_breaks"):
            print("error: Swift compiler crashed")
            sys.exit(65)
        with open(path) as handle:
            plan = json.load(handle)
        outcome = {"done": 0}
        for step in plan["steps"]:
            self.calls.append("driver %s %s in %s" % (step["verb"], step["value"], step["app"]))
            if step["verb"] in ("tap", "wait") and step["value"] not in self.state["screen"]:
                outcome["failure"] = "nothing labelled \"%s\" after %s s" % (step["value"], step["timeout"])
                with open(plan["failureScreenshot"], "wb") as handle:
                    handle.write(b"png")
                break
            if step["verb"] in ("screenshot", "tree"):
                with open(step["value"], "w") as handle:
                    handle.write(step["verb"])
            outcome["done"] += 1
        with open(plan["outcome"], "w") as handle:
            json.dump(outcome, handle)
        sys.exit(65 if "failure" in outcome else 0)

    def simctl(self, args):
        devices = self.state["devices"]
        if args[:2] == ["list", "runtimes"]:
            print(json.dumps({"runtimes": self.state["runtimes"]}))
        elif args[:2] == ["list", "devices"]:
            grouped = {}
            for d in devices:
                grouped.setdefault(d["runtime"], []).append({k: v for k, v in d.items() if k != "runtime"})
            print(json.dumps({"devices": grouped}))
        elif args[0] == "create":
            udid = "UDID-%d" % (len(devices) + 100)
            devices.append({"name": args[1], "udid": udid, "state": "Shutdown", "runtime": args[3],
                            "isAvailable": True})
            print(udid)
        elif args[0] == "delete":
            d = self.device(args[1])
            if d.get("deleted_elsewhere"):
                sys.exit("Invalid device: %s" % args[1])
            devices.remove(d)
        elif args[0] == "shutdown":
            self.device(args[1])["state"] = "Shutdown"
        elif args[0] == "bootstatus":
            self.device(args[1])["state"] = "Booted"
        elif args[:3] == ["io", args[1], "screenshot"]:
            with open(args[3], "wb") as handle:
                handle.write(b"png")


IOS_26 = {"identifier": "com.apple.CoreSimulator.SimRuntime.iOS-26-0", "name": "iOS 26.0", "version": "26.0",
          "platform": "iOS", "isAvailable": True,
          "supportedDeviceTypes": [{"name": "iPhone 16e", "productFamily": "iPhone"},
                                   {"name": "iPhone 17 Pro", "productFamily": "iPhone"},
                                   {"name": "iPad Pro 13-inch (M5)", "productFamily": "iPad"}]}
IOS_18 = dict(IOS_26, identifier="com.apple.CoreSimulator.SimRuntime.iOS-18-6", name="iOS 18.6", version="18.6",
              supportedDeviceTypes=[{"name": "iPhone 16 Pro", "productFamily": "iPhone"}])
WATCH = dict(IOS_26, identifier="com.apple.CoreSimulator.SimRuntime.watchOS-26-0", name="watchOS 26.0",
             platform="watchOS", supportedDeviceTypes=[{"name": "Apple Watch Series 11", "productFamily": "Apple Watch"}])


def git(cwd, *args):
    subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def a_device(name, udid, state="Shutdown"):
    return {"name": name, "udid": udid, "state": state, "runtime": IOS_26["identifier"], "isAvailable": True}


WORKTREES = ("tester-list", "tester-other", "list")


def worktrees_layout(base):
    """A repository `demo` with the worktrees of two testers and a builder."""
    main = os.path.join(base, "demo")
    git(base, "init", "-q", "-b", "main", main)
    git(main, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-q", "--allow-empty", "-m", "i")
    for name in WORKTREES:
        git(main, "worktree", "add", "-q", "--detach", os.path.join(main, ".claude", "worktrees", name))


class SimTest(unittest.TestCase):
    """A tester session in `.claude/worktrees/tester-list` of repo `demo`, with a fake Xcode."""

    @classmethod
    def setUpClass(cls):
        built(worktrees_layout)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = os.path.realpath(tmp.name)
        copy_into(base, worktrees_layout)
        self.worktrees = {name: os.path.join(base, "demo", ".claude", "worktrees", name) for name in WORKTREES}
        with open(os.path.join(self.worktrees["tester-list"], "App.xcodeproj"), "w"):
            pass
        self.tmpdir = os.path.join(base, "session-tmp")
        os.makedirs(self.tmpdir)
        self.xcode = FakeXcode()
        fake = mock.patch.object(subprocess, "run", side_effect=self.xcode.run)
        fake.start()
        self.addCleanup(fake.stop)
        self.set_state(runtimes=[WATCH, IOS_18, IOS_26], schemes=["App"],
                       devices=[a_device("iPhone 17 Pro", "USER-PHONE", "Booted")])
        environment = mock.patch.dict(os.environ, {"TMPDIR": self.tmpdir})
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.worktrees["tester-list"])

    def set_state(self, **fields):
        self.xcode.state.update(fields)

    def state(self):
        return self.xcode.state

    def device_names(self):
        return sorted(device["name"] for device in self.state()["devices"])

    def calls(self):
        return list(self.xcode.calls)

    def clear_log(self):
        self.xcode.calls.clear()

    def suede(self, *argv, cwd=None):
        """Runs `suede sim <argv>` in `cwd`; returns (exit status, what it printed)."""
        if cwd:
            os.chdir(cwd)
        out = io.StringIO()
        status = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                cli.main(["sim"] + list(argv))
            except SystemExit as stopped:
                status = stopped.code if isinstance(stopped.code, int) else 1
                if not isinstance(stopped.code, int):
                    out.write(str(stopped.code))
        return status, out.getvalue()

    def started(self, *argv, cwd=None):
        status, shown = self.suede("start", *argv, cwd=cwd)
        self.assertEqual(status, 0, shown)
        return shown


class StartAndStopTest(SimTest):
    def test_start_makes_and_boots_one_device_named_for_the_task_on_the_newest_ios(self):
        now = int(time.time())
        shown = self.started()
        mine = [d for d in self.state()["devices"] if d["name"].startswith("suede-tester-list-")]
        self.assertEqual(len(mine), 1, self.state()["devices"])
        self.assertGreaterEqual(int(mine[0]["name"].rsplit("-", 1)[1]), now)
        self.assertEqual(mine[0]["state"], "Booted")
        create = [call for call in self.calls() if " create " in call]
        self.assertEqual(create, ["xcrun simctl create %s iPhone 17 Pro %s" % (mine[0]["name"], IOS_26["identifier"])])
        self.assertEqual(self.calls()[-1], "xcrun simctl bootstatus %s -b" % mine[0]["udid"])
        self.assertIn(mine[0]["name"], shown)

    def test_start_takes_a_device_type(self):
        self.started("--device", "iPhone 16e")
        self.assertIn(" create ", " ".join(self.calls()))
        self.assertTrue(any(call.endswith("iPhone 16e " + IOS_26["identifier"]) for call in self.calls()),
                        self.calls())

    def test_starting_twice_reuses_the_running_device(self):
        self.started()
        first = self.device_names()
        self.clear_log()
        shown = self.started()
        self.assertEqual(self.device_names(), first)
        self.assertFalse([call for call in self.calls() if " create " in call], self.calls())
        self.assertIn("reusing", shown)

    def test_stop_deletes_only_its_own_device(self):
        self.started()
        mine = [d for d in self.state()["devices"] if d["name"].startswith("suede-tester-list-")][0]
        self.clear_log()
        status, shown = self.suede("stop")
        self.assertEqual(status, 0, shown)
        self.assertEqual(self.calls(), ["xcrun simctl list devices --json",
                                        "xcrun simctl shutdown %s" % mine["udid"],
                                        "xcrun simctl delete %s" % mine["udid"]])
        self.assertEqual(self.device_names(), ["iPhone 17 Pro"])

    def test_stop_with_no_device_says_so_and_touches_nothing(self):
        status, shown = self.suede("stop")
        self.assertEqual(status, 0, shown)
        self.assertIn("no Simulator", shown)
        self.assertEqual(self.calls(), ["xcrun simctl list devices --json"])

    def test_two_testers_each_get_their_own_device_and_stop_only_their_own(self):
        self.started()
        self.started(cwd=self.worktrees["tester-other"])
        names = self.device_names()
        self.assertEqual(len([n for n in names if n.startswith("suede-tester-list-")]), 1, names)
        self.assertEqual(len([n for n in names if n.startswith("suede-tester-other-")]), 1, names)
        self.suede("stop", cwd=self.worktrees["tester-other"])
        names = self.device_names()
        self.assertEqual(len([n for n in names if n.startswith("suede-tester-list-")]), 1, names)
        self.assertFalse([n for n in names if n.startswith("suede-tester-other-")], names)

    def test_a_task_whose_name_extends_another_is_not_its_device(self):
        recent = int(time.time()) - 60
        self.set_state(devices=[a_device("suede-tester-list-2-%d" % recent, "OTHER", "Booted")])
        self.started()
        self.assertEqual(len([n for n in self.device_names() if n.startswith("suede-tester-list-2-")]), 1)
        self.assertEqual(len(self.device_names()), 2, self.device_names())
        self.suede("stop")
        self.assertEqual(self.device_names(), ["suede-tester-list-2-%d" % recent])


class StaleCleanupTest(SimTest):
    def test_start_removes_stale_tester_devices_and_leaves_every_other_device_alone(self):
        stale = int(time.time()) - sim.STALE_SECONDS - 60
        recent = int(time.time()) - 60
        self.set_state(devices=[a_device("iPhone 17 Pro", "USER-PHONE", "Booted"),
                                a_device("suede-tester-gone-%d" % stale, "STALE-BOOTED", "Booted"),
                                a_device("suede-tester-older-%d" % stale, "STALE-SHUT"),
                                a_device("suede-tester-other-%d" % recent, "LIVE-TESTER", "Booted"),
                                a_device("suede-test-list-%d" % stale, "BUILDER-TEST", "Booted")])
        self.started()
        calls = self.calls()
        touched = [call for call in calls if call.split()[2] in ("shutdown", "delete", "erase")]
        self.assertEqual(touched, ["xcrun simctl shutdown STALE-BOOTED", "xcrun simctl delete STALE-BOOTED",
                                   "xcrun simctl delete STALE-SHUT"])
        self.assertLess(calls.index("xcrun simctl delete STALE-SHUT"),
                        [i for i, call in enumerate(calls) if " create " in call][0])
        names = self.device_names()
        for kept in ("iPhone 17 Pro", "suede-tester-other-%d" % recent, "suede-test-list-%d" % stale):
            self.assertIn(kept, names)
        self.assertNotIn("suede-tester-gone-%d" % stale, names)

    def test_a_stale_device_another_tester_already_deleted_does_not_stop_start(self):
        stale = int(time.time()) - sim.STALE_SECONDS - 60
        gone = dict(a_device("suede-tester-gone-%d" % stale, "RACED"), deleted_elsewhere=True)
        self.set_state(devices=[gone])
        shown = self.started()
        self.assertIn("RACED", shown)
        self.assertEqual(len([n for n in self.device_names() if n.startswith("suede-tester-list-")]), 1)

    def test_no_call_ever_erases_or_bulk_deletes(self):
        stale = int(time.time()) - sim.STALE_SECONDS - 60
        self.set_state(devices=[a_device("suede-tester-gone-%d" % stale, "STALE")])
        self.started()
        self.suede("stop")
        for call in self.calls():
            self.assertNotIn("erase", call)
            self.assertNotIn("delete all", call)
            self.assertNotIn("delete unavailable", call)
            self.assertNotIn("runtime", call.split()[2:3])


class MissingToolsTest(SimTest):
    def test_no_ios_runtime_fails_in_one_line_and_creates_nothing(self):
        self.set_state(runtimes=[WATCH, dict(IOS_26, isAvailable=False)])
        status, shown = self.suede("start")
        self.assertNotEqual(status, 0)
        self.assertEqual(len(shown.strip().splitlines()), 1, shown)
        self.assertIn("no iOS Simulator runtime", shown)
        self.assertFalse([call for call in self.calls() if " create " in call or "download" in call.lower()])
        self.assertEqual(self.device_names(), ["iPhone 17 Pro"])

    def test_no_xcode_fails_naming_it(self):
        git_only = os.path.join(os.path.dirname(self.tmpdir), "git-only")
        os.makedirs(git_only)
        os.symlink(shutil.which("git"), os.path.join(git_only, "git"))
        with mock.patch.dict(os.environ, {"PATH": git_only}), mock.patch.object(subprocess, "run", REAL_RUN):
            status, shown = self.suede("start")
        self.assertNotEqual(status, 0)
        self.assertIn("xcrun", shown)


class OutsideATesterWorktreeTest(SimTest):
    def test_a_builder_worktree_is_refused_before_any_simulator_call(self):
        status, shown = self.suede("start", cwd=self.worktrees["list"])
        self.assertNotEqual(status, 0)
        self.assertIn("tester-", shown)
        self.assertEqual(self.calls(), [])


class VerbsTest(SimTest):
    def setUp(self):
        super().setUp()
        self.started()
        self.udid = [d for d in self.state()["devices"] if d["name"].startswith("suede-tester-list-")][0]["udid"]
        self.clear_log()

    def test_build_install_and_launch_run_the_built_app_with_its_arguments(self):
        status, shown = self.suede("build")
        self.assertEqual(status, 0, shown)
        derived = os.path.join(self.worktrees["tester-list"], ".build", "suede-sim")
        build = [call for call in self.calls() if call.startswith("xcodebuild build")][0]
        self.assertIn("-project App.xcodeproj -scheme App -destination id=%s -derivedDataPath %s"
                      % (self.udid, derived), build)
        self.assertIn("DEVELOPMENT_TEAM=", build.split())
        self.assertEqual(self.suede("install")[0], 0)
        self.assertEqual(self.suede("launch", "--", "-sample-data", "decay")[0], 0)
        app = os.path.join(derived, "Build", "Products", "Debug-iphonesimulator", "App.app")
        self.assertEqual([call for call in self.calls() if "list devices" not in call][-2:], [
            "xcrun simctl install %s %s" % (self.udid, app),
            "xcrun simctl launch --terminate-running-process %s com.example.app -sample-data decay" % self.udid])

    def test_build_with_several_schemes_lists_them_and_builds_nothing(self):
        self.set_state(schemes=["App", "Widgets"])
        status, shown = self.suede("build")
        self.assertNotEqual(status, 0)
        self.assertIn("App, Widgets", shown)
        self.assertIn("--scheme", shown)
        self.assertFalse([call for call in self.calls() if call.startswith("xcodebuild build")])
        self.set_state(schemes=["App", "Widgets"])
        self.assertEqual(self.suede("build", "--scheme", "Widgets")[0], 0)
        self.assertIn("-scheme Widgets", self.calls()[-1])

    def test_install_before_build_says_to_build(self):
        status, shown = self.suede("install")
        self.assertNotEqual(status, 0)
        self.assertIn("suede sim build", shown)

    def test_settings_verbs_act_on_the_testers_device(self):
        self.suede("build")
        self.clear_log()
        for argv in (["privacy", "grant", "photos"], ["appearance", "dark"],
                     ["content-size", "accessibility-extra-extra-extra-large"]):
            status, shown = self.suede(*argv)
            self.assertEqual(status, 0, shown)
        self.assertEqual([call for call in self.calls() if "list devices" not in call], [
            "xcrun simctl privacy %s grant photos com.example.app" % self.udid,
            "xcrun simctl ui %s appearance dark" % self.udid,
            "xcrun simctl ui %s content_size accessibility-extra-extra-extra-large" % self.udid])

    def test_verbs_before_start_say_to_start(self):
        self.suede("stop")
        status, shown = self.suede("appearance", "dark")
        self.assertNotEqual(status, 0)
        self.assertIn("suede sim start", shown)

    def test_a_screenshot_in_the_worktree_or_tmpdir_is_written(self):
        for path in (os.path.join(self.worktrees["tester-list"], "shot.png"), os.path.join(self.tmpdir, "shot.png"),
                     "relative.png"):
            status, shown = self.suede("screenshot", path)
            self.assertEqual(status, 0, shown)
            self.assertTrue(os.path.exists(path), path)

    def test_a_screenshot_outside_the_worktree_and_tmpdir_is_refused_and_nothing_is_written(self):
        home = os.path.expanduser("~")
        link = os.path.join(self.worktrees["tester-list"], "escape")
        os.symlink(os.path.dirname(self.worktrees["tester-list"]), link)
        for path in (os.path.join(home, "Desktop", "suede-sim-test.png"), "~/.ssh/suede-sim-test",
                     os.path.join(self.worktrees["tester-other"], "x.png"), "../tester-other/y.png",
                     os.path.join(link, "z.png")):
            status, shown = self.suede("screenshot", path)
            self.assertNotEqual(status, 0, path)
            self.assertIn("nothing written", shown)
            self.assertFalse(os.path.exists(os.path.expanduser(path)), path)
        self.assertFalse([call for call in self.calls() if "screenshot" in call], self.calls())

    def test_a_push_payload_outside_the_worktree_is_refused_before_anything_runs(self):
        self.suede("build")
        outside = os.path.join(self.worktrees["tester-other"], "payload.json")
        inside = os.path.join(self.worktrees["tester-list"], "payload.json")
        for path in (outside, inside):
            with open(path, "w") as handle:
                json.dump({"aps": {"alert": "Rings closed"}}, handle)
        self.clear_log()
        status, shown = self.suede("push", outside)
        self.assertNotEqual(status, 0)
        self.assertIn("nothing sent", shown)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.suede("push", inside)[0], 0)
        self.assertEqual(self.calls()[-1], "xcrun simctl push %s com.example.app %s" % (self.udid, inside))

    def test_two_built_apps_are_named_and_the_tester_is_not_told_to_build_again(self):
        self.suede("build")
        products = os.path.join(self.worktrees["tester-list"], ".build", "suede-sim", "Build", "Products",
                                "Debug-iphonesimulator")
        os.makedirs(os.path.join(products, "Widgets.app"))
        status, shown = self.suede("install")
        self.assertNotEqual(status, 0)
        self.assertIn("more than one app", shown)
        self.assertIn("App.app", shown)
        self.assertIn("Widgets.app", shown)
        self.assertNotIn("suede sim build", shown)


class DriveTest(SimTest):
    def setUp(self):
        super().setUp()
        self.started()
        self.udid = [d for d in self.state()["devices"] if d["name"].startswith("suede-tester-list-")][0]["udid"]
        self.assertEqual(self.suede("build")[0], 0)
        self.set_state(screen=["Continue", "Turn On All", "Connected"])
        self.clear_log()

    def drive(self, steps):
        path = os.path.join(self.worktrees["tester-list"], "steps.json")
        with open(path, "w") as handle:
            handle.write(steps if isinstance(steps, str) else json.dumps(steps))
        return self.suede("drive", "steps.json")

    def driven(self):
        return [call[len("driver "):] for call in self.calls() if call.startswith("driver ")]

    def assert_refused(self, steps, *reasons):
        status, shown = self.drive(steps)
        self.assertNotEqual(status, 0, "expected %s refused" % (steps,))
        for reason in reasons:
            self.assertIn(reason, shown)
        self.assertEqual(self.calls(), [], "nothing may run for %s" % (steps,))

    def test_first_launch_taps_through_the_permissions_to_the_connected_screen(self):
        status, shown = self.drive([{"tap": "Continue"}, {"tap": "Turn On All"}, {"alert": "allow"},
                                    {"wait": "Connected", "timeout": 30}, {"screenshot": "connected.png"}])
        self.assertEqual(status, 0, shown)
        self.assertEqual(self.driven(), [
            "tap Continue in com.example.app", "tap Turn On All in com.example.app", "alert allow in com.example.app",
            "wait Connected in com.example.app",
            "screenshot %s in com.example.app" % os.path.join(self.worktrees["tester-list"], "connected.png")])
        self.assertTrue(os.path.exists("connected.png"))
        for line in ("1 tap Continue: done", "3 alert allow: done", "5 screenshot connected.png: done"):
            self.assertIn(line, shown.splitlines())

    def test_the_driver_runs_on_the_testers_own_device_and_never_on_a_clone_of_it(self):
        self.assertEqual(self.drive([{"tap": "Continue"}])[0], 0)
        test = [call for call in self.calls() if call.startswith("xcodebuild test")]
        self.assertEqual(len(test), 1, self.calls())
        self.assertIn("-destination id=%s " % self.udid, test[0])
        self.assertIn("-parallel-testing-enabled NO", test[0])
        self.assertIn("DEVELOPMENT_TEAM=", test[0].split())

    def test_the_app_is_still_the_only_built_app_after_a_drive(self):
        self.drive([{"tap": "Continue"}])
        self.assertEqual(self.suede("install")[0], 0)

    def test_a_denied_permission_is_fixed_in_settings_and_the_app_reopened(self):
        self.set_state(screen=["Notifications"])
        settings = "com.apple.Preferences"
        status, shown = self.drive([{"alert": "deny"}, {"home": True}, {"reopen": True, "app": settings},
                                    {"swipe": "up", "app": settings}, {"tap": "Notifications", "app": settings},
                                    {"reopen": True}, {"type": "Sam"}, {"tree": "tree.txt"}])
        self.assertEqual(status, 0, shown)
        self.assertEqual([step.split()[0] + " " + step.split()[-1] for step in self.driven()], [
            "alert com.example.app", "home com.example.app", "reopen " + settings, "swipe " + settings,
            "tap " + settings, "reopen com.example.app", "type com.example.app", "tree com.example.app"])
        self.assertTrue(os.path.exists("tree.txt"))

    def test_a_label_that_never_appears_fails_the_step_with_a_screenshot_and_stops(self):
        status, shown = self.drive([{"tap": "Continue"}, {"wait": "Streak saved", "timeout": 3},
                                    {"tap": "Connected"}])
        self.assertNotEqual(status, 0)
        self.assertEqual(len(self.driven()), 2, self.driven())
        self.assertIn("1 tap Continue: done", shown.splitlines())
        self.assertIn("step 2 of 3, wait Streak saved", shown)
        self.assertIn("after 3 s", shown)
        screenshot = [word for word in shown.split() if word.endswith(".png")][0]
        self.assertTrue(os.path.exists(screenshot), shown)
        self.assertTrue(screenshot.startswith(self.worktrees["tester-list"]), screenshot)

    def test_a_driver_that_does_not_run_fails_with_what_xcodebuild_printed(self):
        self.set_state(driver_breaks=True)
        status, shown = self.drive([{"tap": "Continue"}])
        self.assertNotEqual(status, 0)
        self.assertIn("Swift compiler crashed", shown)
        self.assertNotIn("done", shown)

    def test_any_other_app_is_refused_before_anything_runs(self):
        for other in ("com.apple.mobilesafari", "com.apple.Preferences.evil", "com.example.app2", None):
            self.assert_refused([{"tap": "Continue"}, {"tap": "Address", "app": other}],
                                "step 2", "com.example.app, com.apple.springboard, com.apple.Preferences")

    def test_output_outside_the_worktree_is_refused_before_anything_runs(self):
        for verb in ("screenshot", "tree"):
            for path in ("~/Desktop/suede-sim-test", "../tester-other/x",
                         os.path.join(self.worktrees["tester-other"], "x")):
                self.assert_refused([{"tap": "Continue"}, {verb: path}], "nothing driven")
                self.assertFalse(os.path.exists(os.path.expanduser(path)), path)

    def test_a_steps_file_outside_the_worktree_is_refused(self):
        outside = os.path.join(self.worktrees["tester-other"], "steps.json")
        with open(outside, "w") as handle:
            json.dump([{"tap": "Continue"}], handle)
        status, shown = self.suede("drive", outside)
        self.assertNotEqual(status, 0)
        self.assertIn("nothing driven", shown)
        self.assertEqual(self.calls(), [])

    def test_a_mistake_in_the_steps_is_named_before_anything_runs(self):
        for steps, reason in (("[{", "not JSON"), ([], "a list of steps"), ({"tap": "Continue"}, "a list of steps"),
                              (["home"], "step 1"), ([{"press": "Continue"}], "step 1"),
                              ([{"tap": "Continue", "wait": "Connected"}], "step 1"),
                              ([{"tap": ""}], "step 1"), ([{"swipe": "sideways"}], "up, down, left or right"),
                              ([{"alert": "maybe"}], "allow or deny"), ([{"home": "yes"}], "true"),
                              ([{"tap": "Continue", "wait_for": 3}], "wait_for"),
                              ([{"wait": "Connected", "timeout": "long"}], "timeout"),
                              ([{"wait": "Connected", "timeout": 0}], "timeout"),
                              ([{"screenshot": "missing-folder/shot.png"}], "missing-folder")):
            self.assert_refused(steps, reason)


class DriverBuildTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("xcodebuild"), "needs Xcode")
    @unittest.skipIf(os.environ.get("SANDBOX_RUNTIME"), "xcodebuild cannot write in an agent's sandbox; the hook can")
    @slow("builds with the real Xcode; CI has none and skips it")
    def test_the_driver_builds_for_the_simulator_from_a_read_only_install(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        installed = os.path.join(os.path.realpath(tmp.name), "sim-driver")
        shutil.copytree(os.path.dirname(sim.DRIVER_PROJECT), installed)
        folders = [folder for folder, _dirs, _files in os.walk(installed)]
        for folder in folders:
            os.chmod(folder, 0o555)
            self.addCleanup(os.chmod, folder, 0o755)
        built = subprocess.run(
            ["xcodebuild", "build-for-testing", "-project", os.path.join(installed, "SuedeSimDriver.xcodeproj"),
             "-scheme", sim.DRIVER_SCHEME, "-destination", "generic/platform=iOS Simulator",
             "-derivedDataPath", os.path.join(os.path.realpath(tmp.name), "derived"),
             "CODE_SIGN_IDENTITY=-", "DEVELOPMENT_TEAM="],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual(built.returncode, 0, built.stdout[-3000:])


class HelpTest(unittest.TestCase):
    def test_help_lists_every_verb_on_one_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["sim", "--help"])
        lines = out.getvalue().splitlines()
        for verb in ("start", "build", "install", "launch", "screenshot", "privacy", "appearance", "content-size",
                     "push", "drive", "stop"):
            described = [line for line in lines if line.split()[:1] == [verb] and len(line.split()) > 1]
            self.assertEqual(len(described), 1, "%s in:\n%s" % (verb, out.getvalue()))
        self.assertNotIn("not built yet", out.getvalue())

    def test_drive_help_shows_every_step(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["sim", "drive", "--help"])
        for step in ("tap", "type", "swipe", "wait", "alert", "home", "reopen", "screenshot", "tree"):
            self.assertIn('{"%s": ' % step, out.getvalue())


if __name__ == "__main__":
    unittest.main()
