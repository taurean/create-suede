"""`suede notes`, `suede release` and `suede publish`. A release is an annotated tag on a commit of its own, made on top
of the base branch as origin has it; that branch and the person's checkout stay as they are."""
import json
import os
import re
import subprocess
import tempfile
from typing import List, NamedTuple, Optional

from . import cli, lib, project_settings, projects, versions

# How often a file gives the project's own version, ahead of any dependency's.
VERSION_FIELDS = {"package.json": 1, "package-lock.json": 2}
INSTALLERS = ("pnpm", "npm", "yarn", "bun")
PASSED = ("success", "neutral", "skipped")


class Place(NamedTuple):
    name: str
    checkout: str
    base: str
    has_origin: bool


def place(name: str) -> Place:
    checkout = projects.listed(name)
    if not lib.repo_root(checkout):
        cli.fail("%s has no repository at %s" % (name, lib.shown(checkout)))
    base = lib.protected_branches(lib.load_contract(checkout))[0]
    return Place(name, checkout, base, lib.git(["remote", "get-url", "origin"], checkout)[0] == 0)


def base_commit(project: Place) -> str:
    """The commit that a release of the project would hold. Reads origin's base branch and tags first."""
    if not project.has_origin:
        return cli.must(["git", "rev-parse", lib.base_ref(project.checkout, {"protected_branches": [project.base]})],
                        cwd=project.checkout)
    cli.must(["git", "fetch", "--quiet", "--tags", "origin", project.base], cwd=project.checkout)
    return cli.must(["git", "rev-parse", "origin/" + project.base], cwd=project.checkout)


def tags(checkout: str) -> List[str]:
    return cli.must(["git", "tag", "--list"], cwd=checkout).splitlines()


def notes(checkout: str, commit: str, last: Optional[str]) -> List[str]:
    """One line for each change that merged since the release `last`, newest first."""
    since = ["^" + last] if last else []
    return cli.must(["git", "log", "--first-parent", "--format=%s", commit] + since, cwd=checkout).splitlines()


def file_at(checkout: str, commit: str, path: str) -> Optional[str]:
    code, text, _errors = lib.read(["git", "show", "%s:%s" % (commit, path)], cwd=checkout, timeout=30)
    return text if code == 0 else None


def cmd_notes(args) -> None:
    project = place(args.project)
    commit, released = base_commit(project), tags(project.checkout)
    last = versions.newest(released)
    changes = notes(project.checkout, commit, last)
    if args.json:
        manifest = versions.manifest(file_at(project.checkout, commit, "package.json"))
        version, chosen = last or manifest.version, project_settings.of(project.name, project.checkout)
        print(json.dumps({
            "commit": commit, "last": last, "version": version, "tags": released, "notes": changes,
            "versioning": versions.scheme(version, chosen.get("versioning") or manifest.versioning)}))
        return
    print("\n".join("- " + change for change in changes) or "No notes yet. Merging a task adds one.")


def cmd_release(args) -> None:
    cli.person_only("release")
    project = place(args.project)
    if not project.has_origin:
        cli.fail("%s has no origin to push a release to. Nothing was tagged." % project.name)
    if not versions.numbers(args.version):
        cli.fail("%s is not a version such as 1.2.0 or 2026.12.21. Nothing was tagged." % args.version)
    commit, released = base_commit(project), tags(project.checkout)
    if commit != args.commit:
        cli.fail("something merged in %s just now. Nothing was tagged. Run `suede release` again." % project.name)
    if args.version in released:
        cli.fail("%s already has the tag %s. Nothing was tagged." % (project.name, args.version))
    last = versions.newest(released)
    changes = notes(project.checkout, commit, last)
    if not changes:
        cli.fail("Nothing has merged in %s since %s." % (project.name, last))
    refuse_unless_green(project, commit)
    push_tag(project, args.version, with_version(project.checkout, commit, args.version),
             "%s\n\n%s\n" % (args.version, "\n".join("- " + change for change in changes)))
    print("\u2713 Tagged %s %s" % (project.name, args.version))


def refuse_unless_green(project: Place, commit: str) -> None:
    subject = "%s was not tagged: cannot read CI on %s" % (project.name, commit[:8])
    runs = cli.api_field("commits/%s/check-runs?per_page=100" % commit, "check_runs", project.checkout, subject)
    statuses = cli.api_field("commits/%s/status" % commit, "statuses", project.checkout, subject)
    waiting = [run["name"] for run in runs if run["status"] != "completed"]
    waiting += [status["context"] for status in statuses if status["state"] == "pending"]
    failed = [run["name"] for run in runs if run["status"] == "completed" and run["conclusion"] not in PASSED]
    failed += [status["context"] for status in statuses if status["state"] in ("failure", "error")]
    if failed:
        cli.fail("CI fails on %s of %s: %s. Nothing was tagged." % (project.base, project.name, ", ".join(failed)))
    if waiting:
        cli.fail("CI still runs on %s of %s: %s. Nothing was tagged; try again when it is done."
                 % (project.base, project.name, ", ".join(waiting)))
    # A commit that merged a moment ago has no checks yet, which looks like a project without CI.
    if not runs and not statuses and cli.api_field("actions/runs?branch=%s&event=push&per_page=1" % project.base,
                                                   "workflow_runs", project.checkout, subject):
        cli.fail("CI has not run on %s, the last commit on %s of %s. Nothing was tagged."
                 % (commit[:8], project.base, project.name))


def with_version(checkout: str, commit: str, version: str) -> str:
    """A commit on top of `commit` whose files give `version`, or `commit` itself when there is nothing to change. It is
    made beside the checkout, in an index of its own."""
    changed = {}
    number = version.lstrip("v")
    old = versions.manifest(file_at(checkout, commit, "package.json")).version
    for path, count in VERSION_FIELDS.items():
        text = old and file_at(checkout, commit, path)
        if text:
            changed[path] = re.sub(r'("version"\s*:\s*)"%s"' % re.escape(old), r'\g<1>"%s"' % number, text, count=count)
    if not changed:
        return commit
    with tempfile.TemporaryDirectory() as scratch:
        environment = dict(os.environ, GIT_INDEX_FILE=os.path.join(scratch, "index"))

        def git(*args: str, text: Optional[str] = None) -> str:
            proc = subprocess.run(["git"] + list(args), cwd=checkout, env=environment, input=text,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            if proc.returncode != 0:
                cli.fail("nothing was tagged: `git %s` failed: %s" % (args[0], proc.stderr.strip()))
            return proc.stdout.strip()

        git("read-tree", commit)
        for path, text in changed.items():
            mode = git("ls-files", "--stage", "--", path).split()[0]
            blob = git("hash-object", "-w", "--stdin", text=text)
            git("update-index", "--cacheinfo", "%s,%s,%s" % (mode, blob, path))
        tree = git("write-tree")
        if tree == git("rev-parse", commit + "^{tree}"):
            return commit
        return git("commit-tree", tree, "-p", commit, "-m", "Release " + version)


def push_tag(project: Place, version: str, commit: str, message: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".md") as body:
        body.write(message)
        body.flush()
        # A note may start with `#`, which git would take for a comment.
        cli.must(["git", "tag", "-a", version, "-F", body.name, "--cleanup=whitespace", commit], cwd=project.checkout)
    code, _output, errors = lib.read(["git", "push", "--quiet", "origin", "refs/tags/" + version], cwd=project.checkout)
    if code != 0:
        lib.git(["tag", "-d", version], project.checkout)
        cli.fail("%s was not released: the tag could not be pushed, and was taken away again.\n%s"
                 % (project.name, lib.tail(errors)))


def newest_release(project: Place) -> str:
    if project.has_origin:
        base_commit(project)
    return versions.newest(tags(project.checkout)) or cli.fail(
        "%s has no release yet. Run suede release first." % project.name)


def cmd_publish(args) -> None:
    project = place(args.project)
    chosen = project_settings.of(project.name, project.checkout)
    if args.json:
        tag = newest_release(project)
        print(json.dumps({"tag": tag, "publish": chosen.get("publish"), "published": chosen.get("published") == tag}))
        return
    cli.person_only("publish")
    if not args.tag or not args.command_line:
        cli.fail("publish needs --tag and --command; the npm package's `suede publish` asks for them")
    if args.command_line != (chosen.get("publish") or {}).get("command"):
        cli.fail("%s is not published with `%s`. Nothing was run. `suede config` changes how it is."
                 % (project.name, args.command_line))
    cli.must(["git", "rev-parse", "--verify", "refs/tags/" + args.tag], cwd=project.checkout)
    with tempfile.TemporaryDirectory(prefix="suede-publish-") as scratch:
        code = run_at_tag(project, args.tag, args.install, args.command_line, os.path.join(scratch, project.name))
    if code != 0:
        cli.fail("`%s` ended with code %d, so %s %s is not published. Run suede publish to try again."
                 % (args.command_line, code, project.name, args.tag))
    project_settings.change(project.name, project.checkout, published=args.tag)
    print("\u2713 %s %s is published." % (project.name, args.tag))


def run_at_tag(project: Place, tag: str, installer: Optional[str], command: str, folder: str) -> int:
    """Runs the command, on this terminal, in a checkout of the tag that is thrown away; returns its exit code."""
    cli.must(["git", "clone", "--quiet", "--shared", "--branch", tag, "-c", "advice.detachedHead=false",
              project.checkout, folder])
    if project.has_origin:
        origin = cli.must(["git", "remote", "get-url", "origin"], cwd=project.checkout)
        cli.must(["git", "remote", "set-url", "origin", origin], cwd=folder)
    if installer:
        print("Installing dependencies\u2026", flush=True)
        code, output = lib.run([installer, "install"], cwd=folder)
        if code != 0:
            cli.fail("`%s install` failed, so %s %s is not published:\n%s"
                     % (installer, project.name, tag, lib.tail(output)))
    return subprocess.run(command, cwd=folder, shell=True).returncode


def register(add) -> None:
    listing = add("notes", cmd_notes, "print one line for each change that merged since the last release")
    listing.add_argument("project")
    listing.add_argument("--json", action="store_true", help="also the last release, and the commit that is next")

    releasing = add("release", cmd_release, "tag a version of what is on the base branch; `suede release` of the npm "
                                            "package picks the version")
    releasing.add_argument("project")
    releasing.add_argument("version")
    releasing.add_argument("--commit", required=True, help="the base branch's commit that the person saw the notes of")

    publishing = add("publish", cmd_publish, "run the project's own publish command at a release; `suede publish` of "
                                             "the npm package asks for it")
    publishing.add_argument("project")
    publishing.add_argument("--json", action="store_true", help="print the newest release and how it is published")
    publishing.add_argument("--tag", help="the release to publish")
    publishing.add_argument("--command", dest="command_line", help="the saved command, as the person agreed to it")
    publishing.add_argument("--install", choices=INSTALLERS, help="install the dependencies first, with this")
