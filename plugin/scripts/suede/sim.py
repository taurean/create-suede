"""`suede sim`: the hands-on tester's throwaway iOS Simulator, one per tester worktree."""
import argparse
import glob
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time
from typing import List, NoReturn, Optional, Tuple

from . import lib

DEVICE_PREFIX = "suede-tester-"
OWN_DEVICE = re.compile(re.escape(DEVICE_PREFIX) + r"(.+)-(\d+)")
# Well past the length of any tester session, so a live tester's device is never taken for a dead one's.
STALE_SECONDS = 3 * 60 * 60
DERIVED_DATA = os.path.join(".build", "suede-sim")
CONTENT_SIZES = ["extra-small", "small", "medium", "large", "extra-large", "extra-extra-large",
                 "extra-extra-extra-large", "accessibility-medium", "accessibility-large",
                 "accessibility-extra-large", "accessibility-extra-extra-large",
                 "accessibility-extra-extra-extra-large"]
# Beside this package, because `suede lock` and `suede install` copy the scripts folder whole.
DRIVER_PROJECT = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "sim-driver",
                              "SuedeSimDriver.xcodeproj")
DRIVER_SCHEME = "SuedeSimDriver"
DRIVER_DERIVED_DATA = os.path.join(".build", "suede-sim-driver")
DRIVES = os.path.join(".build", "suede-sim-drives")
SYSTEM_APPS = ["com.apple.springboard", "com.apple.Preferences"]
STEP_TIMEOUT_SECONDS = 10
CHOICES = {"swipe": ["up", "down", "left", "right"], "alert": ["allow", "deny"]}
STEP_OPTIONS = {"tap": {"app", "timeout"}, "type": {"app"}, "swipe": {"app"}, "wait": {"app", "timeout"},
                "alert": {"timeout"}, "home": set(), "reopen": {"app"}, "screenshot": set(), "tree": {"app"}}
DRIVE_HELP = """\
steps.json is a list of steps, run in order until one fails. A drive begins by bringing the app to the front.

  {"tap": "Continue"}          tap the element with this exact label or identifier
  {"type": "Buy milk"}         type into the focused field; tap it first
  {"swipe": "up"}              up, down, left or right
  {"wait": "Connected"}        wait for the element with this exact label or identifier
  {"alert": "allow"}           allow or deny the system alert, such as notifications or location
  {"home": true}               go to the Home Screen
  {"reopen": true}             bring the app back to the front
  {"screenshot": "shot.png"}   save a PNG of the screen
  {"tree": "tree.txt"}         save the elements on screen, with their labels and identifiers

"app" on tap, type, swipe, wait, reopen and tree names another app to act on: com.apple.springboard (the Home
Screen) or com.apple.Preferences (Settings). "timeout" on tap, wait and alert is in seconds; the default is %d.
A failed step saves a screenshot of what was on screen.""" % STEP_TIMEOUT_SECONDS


def fail(message: str) -> NoReturn:
    sys.exit("suede sim: " + message)


def run(cmd: List[str]) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    except FileNotFoundError:
        fail("`%s` is not on PATH: Xcode is not installed" % cmd[0])
    return proc.returncode, proc.stdout, proc.stderr


def simctl(*args: str) -> str:
    code, out, err = run(["xcrun", "simctl"] + list(args))
    if code != 0:
        fail("`xcrun simctl %s` failed: %s" % (" ".join(args[:2]), lib.tail(err or out)))
    return out


def worktree() -> str:
    return os.path.realpath(lib.repo_root(os.getcwd()) or os.getcwd())


def task() -> str:
    name = lib.task_name(os.getcwd())
    prefix = lib.WORKTREE_PREFIXES["test"]
    if not name.startswith(prefix):
        fail("runs only in a hands-on tester's tester- worktree; this is %s" % name)
    return name[len(prefix):]


def tester_devices() -> List[Tuple[re.Match, dict]]:
    listed = json.loads(simctl("list", "devices", "--json"))["devices"]
    found = []
    for devices in listed.values():
        for device in devices:
            match = OWN_DEVICE.fullmatch(device["name"])
            if match:
                found.append((match, device))
    return found


def own_device(devices: List[Tuple[re.Match, dict]], name: str) -> Optional[dict]:
    mine = [(int(match.group(2)), device) for match, device in devices if match.group(1) == name]
    return max(mine, key=lambda pair: pair[0])[1] if mine else None


def device_or_fail() -> dict:
    device = own_device(tester_devices(), task())
    if not device:
        fail("this tester has no Simulator; run `suede sim start` first")
    return device


def remove(device: dict) -> None:
    if device["state"] == "Booted":
        simctl("shutdown", device["udid"])
    simctl("delete", device["udid"])


def remove_stale(devices: List[Tuple[re.Match, dict]], now: int) -> None:
    for match, device in devices:
        if now - int(match.group(2)) <= STALE_SECONDS:
            continue
        if device["state"] == "Booted":
            run(["xcrun", "simctl", "shutdown", device["udid"]])
        code, out, err = run(["xcrun", "simctl", "delete", device["udid"]])
        if code != 0:
            # Two testers starting at once both find the same stale device; the one that deletes it second fails.
            print("left stale %s (%s): %s" % (device["name"], device["udid"], (err or out).strip()))


def newest_ios_runtime() -> dict:
    runtimes = [runtime for runtime in json.loads(simctl("list", "runtimes", "--json"))["runtimes"]
                if ".SimRuntime.iOS-" in runtime["identifier"] and runtime["isAvailable"]]
    if not runtimes:
        fail("no iOS Simulator runtime is installed in Xcode, and suede sim downloads none")
    return max(runtimes, key=lambda runtime: [int(part) for part in runtime["version"].split(".")])


def cmd_start(args) -> None:
    name = task()
    now = int(time.time())
    devices = tester_devices()
    remove_stale(devices, now)
    device = own_device([(match, device) for match, device in devices
                         if now - int(match.group(2)) <= STALE_SECONDS], name)
    if device:
        simctl("bootstatus", device["udid"], "-b")
        print("reusing %s (%s), booted" % (device["name"], device["udid"]))
        return
    runtime = newest_ios_runtime()
    device_type = args.device or [kind["name"] for kind in runtime["supportedDeviceTypes"]
                                  if kind["productFamily"] == "iPhone"][-1]
    device_name = "%s%s-%d" % (DEVICE_PREFIX, name, now)
    udid = simctl("create", device_name, device_type, runtime["identifier"]).strip()
    simctl("bootstatus", udid, "-b")
    print("%s (%s), %s on %s, booted" % (device_name, udid, device_type, runtime["name"]))


def cmd_stop(_args) -> None:
    device = own_device(tester_devices(), task())
    if not device:
        print("no Simulator of this tester to stop")
        return
    remove(device)
    print("deleted %s (%s)" % (device["name"], device["udid"]))


def xcode_project(root: str) -> List[str]:
    for kind, flag in (("xcworkspace", "-workspace"), ("xcodeproj", "-project")):
        found = sorted(os.path.basename(path) for path in glob.glob(os.path.join(root, "*." + kind)))
        if len(found) > 1:
            fail("more than one .%s at %s: %s" % (kind, root, ", ".join(found)))
        if found:
            return [flag, found[0]]
    fail("no .xcworkspace or .xcodeproj at %s" % root)


def only_scheme(project: List[str]) -> str:
    code, out, err = run(["xcodebuild", "-list", "-json"] + project)
    if code != 0:
        fail("`xcodebuild -list` failed: %s" % lib.tail(err or out))
    listed = json.loads(out)
    schemes = (listed.get("workspace") or listed.get("project"))["schemes"]
    if len(schemes) != 1:
        fail("%s has schemes %s; pass one with --scheme" % (project[1], ", ".join(schemes)))
    return schemes[0]


def cmd_build(args) -> None:
    device = device_or_fail()
    root = worktree()
    project = xcode_project(root)
    scheme = args.scheme or only_scheme(project)
    derived = os.path.join(root, DERIVED_DATA)
    os.makedirs(derived, exist_ok=True)
    code, out = lib.run(["xcodebuild", "build"] + project +
                        ["-scheme", scheme, "-destination", "id=" + device["udid"], "-derivedDataPath", derived,
                         "CODE_SIGN_IDENTITY=-", "DEVELOPMENT_TEAM="], cwd=root, timeout=3600)
    with open(os.path.join(derived, "build.log"), "w") as handle:
        handle.write(out)
    if code != 0:
        fail("build of %s failed; full log in %s:\n%s" % (scheme, os.path.join(DERIVED_DATA, "build.log"),
                                                         lib.tail(out)))
    print("built %s: %s" % (scheme, built_app()))


def built_app() -> str:
    apps = glob.glob(os.path.join(worktree(), DERIVED_DATA, "Build", "Products", "*-iphonesimulator", "*.app"))
    if not apps:
        fail("no app is built yet; run `suede sim build` first")
    if len(apps) > 1:
        fail("more than one app was built, and suede sim runs only one: %s" % ", ".join(sorted(apps)))
    return apps[0]


def bundle_id() -> str:
    with open(os.path.join(built_app(), "Info.plist"), "rb") as handle:
        return plistlib.load(handle)["CFBundleIdentifier"]


def own_path(path: str, refusal: str) -> str:
    """The real path of `path` when it is inside this tester's worktree or its $TMPDIR."""
    resolved = os.path.realpath(os.path.expanduser(path))
    places = [worktree()] + ([os.path.realpath(os.environ["TMPDIR"])] if os.environ.get("TMPDIR") else [])
    if not any(resolved == place or resolved.startswith(place.rstrip(os.sep) + os.sep) for place in places):
        fail("%s: %s is %s, outside this tester's worktree and $TMPDIR (%s)"
             % (refusal, path, resolved, ", ".join(places)))
    return resolved


def cmd_install(_args) -> None:
    device = device_or_fail()
    app = built_app()
    simctl("install", device["udid"], app)
    print("installed %s" % app)


def cmd_launch(args) -> None:
    device = device_or_fail()
    app_args = args.app_args[1:] if args.app_args[:1] == ["--"] else args.app_args
    print(simctl("launch", "--terminate-running-process", device["udid"], bundle_id(), *app_args).strip())


def cmd_screenshot(args) -> None:
    path = own_path(args.path, "nothing written")
    simctl("io", device_or_fail()["udid"], "screenshot", path)
    print("saved %s" % path)


def cmd_privacy(args) -> None:
    simctl("privacy", device_or_fail()["udid"], args.action, args.service, bundle_id())


def cmd_appearance(args) -> None:
    simctl("ui", device_or_fail()["udid"], "appearance", args.mode)


def cmd_content_size(args) -> None:
    simctl("ui", device_or_fail()["udid"], "content_size", args.size)


def cmd_push(args) -> None:
    payload = own_path(args.payload, "nothing sent")
    simctl("push", device_or_fail()["udid"], bundle_id(), payload)


def read_steps(path: str) -> List[dict]:
    with open(path) as handle:
        try:
            steps = json.load(handle)
        except ValueError as error:
            fail("%s is not JSON: %s" % (path, error))
    if not (isinstance(steps, list) and steps):
        fail("%s must hold a list of steps; `suede sim drive --help` shows them" % path)
    return steps


def checked_step(number: int, step: dict, app: str) -> dict:
    """The step as the driver reads it, or a refusal that names what is wrong with it."""
    def refuse(reason: str) -> NoReturn:
        fail("nothing driven: step %d, %s, %s" % (number, json.dumps(step), reason))

    verbs = [key for key in step if key in STEP_OPTIONS] if isinstance(step, dict) else []
    if len(verbs) != 1:
        refuse("must be an object with exactly one of %s" % ", ".join(STEP_OPTIONS))
    verb = verbs[0]
    unknown = sorted(set(step) - STEP_OPTIONS[verb] - {verb})
    if unknown:
        refuse("has %s, which %s does not take" % (", ".join(unknown), verb))
    value = step[verb]
    if verb in CHOICES:
        if value not in CHOICES[verb]:
            refuse("must say %s or %s" % (", ".join(CHOICES[verb][:-1]), CHOICES[verb][-1]))
    elif verb in ("home", "reopen"):
        if value is not True:
            refuse("must say true")
        value = ""
    elif not (isinstance(value, str) and value):
        refuse("must give %s some text" % verb)
    if verb in ("screenshot", "tree"):
        value = own_path(value, "nothing driven")
        if not os.path.isdir(os.path.dirname(value)):
            refuse("writes into %s, which does not exist" % os.path.dirname(value))
    target = step.get("app", app)
    if target not in [app] + SYSTEM_APPS:
        refuse("targets %s; drive reaches only %s" % (target, ", ".join([app] + SYSTEM_APPS)))
    timeout = step.get("timeout", STEP_TIMEOUT_SECONDS)
    if not (isinstance(timeout, (int, float)) and timeout > 0):
        refuse("must give timeout in seconds, above 0")
    return {"verb": verb, "value": value, "app": target, "timeout": timeout}


def step_label(step: dict) -> str:
    verb = next(key for key in step if key in STEP_OPTIONS)
    return verb if step[verb] is True else "%s %s" % (verb, step[verb])


def cmd_drive(args) -> None:
    steps = read_steps(own_path(args.steps, "nothing driven"))
    app = bundle_id()
    checked = [checked_step(number, step, app) for number, step in enumerate(steps, 1)]
    device = device_or_fail()
    root = worktree()
    os.makedirs(os.path.join(root, DRIVES), exist_ok=True)
    drive = tempfile.mkdtemp(prefix=time.strftime("%H%M%S-"), dir=os.path.join(root, DRIVES))
    plan, outcome_file, screenshot, log = [os.path.join(drive, name) for name in (
        "plan.json", "outcome.json", "failed.png", "xcodebuild.log")]
    with open(plan, "w") as handle:
        json.dump({"app": app, "steps": checked, "outcome": outcome_file, "failureScreenshot": screenshot}, handle)
    # A parallel run would drive a clone of the device, without the app's state.
    code, out = lib.run(["env", "TEST_RUNNER_SUEDE_PLAN=" + plan, "xcodebuild", "test", "-project", DRIVER_PROJECT,
                         "-scheme", DRIVER_SCHEME, "-destination", "id=" + device["udid"],
                         "-derivedDataPath", os.path.join(root, DRIVER_DERIVED_DATA),
                         "-parallel-testing-enabled", "NO", "CODE_SIGN_IDENTITY=-", "DEVELOPMENT_TEAM="],
                        cwd=root, timeout=3600)
    with open(log, "w") as handle:
        handle.write(out)
    outcome = {"done": 0}
    if os.path.exists(outcome_file):
        with open(outcome_file) as handle:
            outcome = json.load(handle)
    done = outcome["done"]
    for number, step in enumerate(steps[:done], 1):
        print("%d %s: done" % (number, step_label(step)))
    if outcome.get("failure"):
        fail("step %d of %d, %s: %s\nthe screen when it failed: %s"
             % (done + 1, len(steps), step_label(steps[done]), outcome["failure"], screenshot))
    if code != 0 or done != len(steps):
        fail("the driver stopped after %d of %d steps; full log in %s:\n%s" % (done, len(steps), log, lib.tail(out)))


def add_verbs(sim: argparse.ArgumentParser) -> None:
    verbs = sim.add_subparsers(dest="verb")
    verbs.required = True

    def add(name: str, handler, summary: str) -> argparse.ArgumentParser:
        verb = verbs.add_parser(name, help=summary, description=summary)
        verb.set_defaults(handler=handler)
        return verb

    add("start", cmd_start, "create and boot this tester's Simulator, or reuse it; delete stale ones"
        ).add_argument("--device", help="device type, such as \"iPhone 17 Pro\"; default: the newest iPhone")
    add("build", cmd_build, "build the worktree's app for the Simulator, with no signing team"
        ).add_argument("--scheme", help="needed when the project has more than one scheme")
    add("install", cmd_install, "install the built app")
    add("launch", cmd_launch, "launch the app; what follows -- are its arguments"
        ).add_argument("app_args", nargs=argparse.REMAINDER)
    add("screenshot", cmd_screenshot, "save a PNG of the screen in the worktree").add_argument("path")
    privacy = add("privacy", cmd_privacy, "grant, revoke or reset a permission for the app")
    privacy.add_argument("action", choices=["grant", "revoke", "reset"])
    privacy.add_argument("service", help="such as photos, location, contacts, calendar or all")
    add("appearance", cmd_appearance, "switch to light or dark mode").add_argument(
        "mode", choices=["light", "dark"])
    add("content-size", cmd_content_size, "set the Dynamic Type text size").add_argument("size", choices=CONTENT_SIZES)
    add("push", cmd_push, "send the app a push payload from the worktree"
        ).add_argument("payload")
    drive = add("drive", cmd_drive, "tap, type, swipe and wait in the app, as a steps file says")
    drive.add_argument("steps", help="a JSON file in the worktree")
    drive.epilog, drive.formatter_class = DRIVE_HELP, argparse.RawDescriptionHelpFormatter
    add("stop", cmd_stop, "delete this tester's Simulator")
