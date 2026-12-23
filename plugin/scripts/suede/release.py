"""`suede release` and `suede publish`. A release is an annotated tag on origin's base branch, or on one commit on top of
it that only gives the version. The base branch and the person's checkout stay as they are.

How a project is published is its own business: Suede runs the one command that its `suede.json` names at the release.
"""
import os
import signal
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, NamedTuple, Optional

from . import cli, git_access, host, identity, lib, project_settings, projects, releases, versions

SIGNING_SECONDS = 60
STOPPED = 128 + signal.SIGINT


class Place(NamedTuple):
    name: str
    checkout: str
    base: str


class Origin(NamedTuple):
    """What origin has. It is asked itself, because a worker can write to what the checkout remembers of it."""
    commit: str
    tags: Dict[str, str]


def place(name: str) -> Place:
    checkout = projects.listed(name)
    if not lib.repo_root(checkout):
        cli.fail("%s has no repository at %s" % (name, lib.shown(checkout)))
    return Place(name, checkout, lib.protected_branches(lib.load_contract(checkout))[0])


def read_origin(project: Place) -> Origin:
    """Fetches what it says is there."""
    if not lib.origins(project.checkout):
        cli.fail("%s has no origin to push a release to. Nothing was tagged." % project.name)
    branch = "refs/heads/" + project.base
    listed = cli.with_origin(["ls-remote", "origin", branch, "refs/tags/*"], project.checkout)
    refs = {ref: commit for commit, tab, ref in (line.partition("\t") for line in listed.splitlines()) if tab}
    if branch not in refs:
        cli.fail("origin of %s has no branch %s. Nothing was tagged." % (project.name, project.base))
    cli.with_origin(["fetch", "--tags", "origin", project.base], project.checkout)
    return Origin(refs[branch], {ref[len("refs/tags/"):]: found for ref, found in refs.items()
                                 if ref.startswith("refs/tags/")})


def next_release(project: Place) -> dict:
    """What `suede release` and `suede publish` of the npm package ask about."""
    checkout, origin = project.checkout, read_origin(project)
    known = releases.tags(checkout)
    last = versions.newest(known)
    manifest = versions.manifest(releases.file_at(checkout, origin.commit, "package.json"))
    scheme = versions.scheme(last or manifest.version,
                             project_settings.versioning(project.name, checkout) or manifest.versioning)
    return {"commit": origin.commit, "last": last, "version": last or manifest.version, "tags": known,
            "ready": ready_version(manifest.version, last, scheme),
            "notes": releases.changes_since(checkout, origin.commit, last), "versioning": scheme,
            "command": releases.publish_command(checkout, origin.commit),
            "tagged": last and tagged(project, last, origin)}


def ready_version(version: Optional[str], last: Optional[str], scheme: Optional[str]) -> Optional[str]:
    """The version in `package.json` when it is ahead of the newest release, which then needs no other. Without any
    release a date there says only when the project began."""
    if not version or not versions.numbers(version):
        return None
    if last:
        return version if versions.numbers(version) > versions.numbers(last) else None
    return version if scheme == versions.SEMVER else None


def tagged(project: Place, tag: str, origin: Origin) -> dict:
    commit = releases.commit_of(project.checkout, tag)
    return {"tag": tag, "commit": commit, "command": releases.publish_command(project.checkout, commit),
            "on_origin": tag in origin.tags, "stray": stray(project, tag, origin),
            "published": project_settings.published(project.name, project.checkout) == tag}


def stray(project: Place, tag: str, origin: Origin) -> Optional[str]:
    """Why nothing in the tag may run or be pushed, when it holds what never merged."""
    if releases.is_of_the_base(project.checkout, tag, origin.commit):
        return None
    there = " && git -C %s push origin :refs/tags/%s" % (project.checkout, tag) if tag in origin.tags else ""
    return ("The tag %s of %s is on a commit that never merged into %s, so nothing in it was run or pushed. If it is no "
            "release of yours, remove it: git -C %s tag -d %s%s"
            % (tag, project.name, project.base, project.checkout, tag, there))


def for_the_person(command: str) -> None:
    """With `--root` a Claude session counts as the person, unless it says that Suede acts."""
    cli.person_only(command)
    if identity.is_suede():
        cli.fail("`suede %s` is for the person only, and Suede acts here. Nothing was changed. Ask them to run it in "
                 "their own terminal." % command)


# Tagging


def cmd_release(args) -> None:
    for_the_person("release")
    project = place(args.project)
    tag_it(project, args.version, args.commit)
    print("\u2713 Tagged %s %s" % (project.name, args.version))


def tag_it(project: Place, version: str, agreed: str, publishes: bool = False) -> str:
    """Sees to it that origin has the tag, and returns its commit. `agreed` is the commit that the person was shown: the
    one the tag is on, or for a new release the last one on the base branch."""
    origin, known = read_origin(project), releases.tags(project.checkout)
    if version not in known:
        changes = refuse_to_tag(project, version, agreed, origin, known, publishes)
        wait_for_green(project, agreed)
        commit = make_tag(project, version, agreed, changes)
        push_tag(project, version)
        return commit
    if releases.commit_of(project.checkout, version) != agreed:
        cli.fail("%s already has the tag %s, on another commit than you were shown. Nothing was tagged."
                 % (project.name, version))
    if not publishes and version in origin.tags:
        cli.fail("%s already has the tag %s. Nothing was tagged." % (project.name, version))
    reason = stray(project, version, origin)
    if reason:
        cli.fail(reason)
    if version not in origin.tags:
        push_tag(project, version)
    return agreed


def refuse_to_tag(project: Place, version: str, agreed: str, origin: Origin, known: List[str],
                  publishes: bool) -> List[str]:
    """Returns what the release would hold."""
    last = versions.newest(known)
    if not versions.numbers(version) or last and versions.numbers(version) <= versions.numbers(last):
        cli.fail("%s is no version after %s. Nothing was tagged." % (version, last or "none"))
    if origin.commit != agreed:
        cli.fail("Something else merged in %s just now, so nothing was tagged. Run the same command again for the new "
                 "notes." % project.name)
    changes = releases.changes_since(project.checkout, agreed, last)
    if not changes:
        cli.fail("Nothing has merged in %s since %s. Nothing was tagged." % (project.name, last))
    if publishes and not releases.publish_command(project.checkout, agreed):
        cli.fail("%s has no publish command on %s. Nothing was tagged." % (project.name, project.base))
    return changes


def wait_for_green(project: Place, commit: str) -> None:
    where, since, has_said = "%s of %s" % (project.base, project.name), time.monotonic(), False
    while True:
        with cli.explained("nothing was tagged: cannot read CI on " + where):
            checks = host.push_checks(project.checkout, project.base, commit)
            starts = bool(checks) or host.runs_ci(project.checkout, project.base)
        failed = ["%s (%s)" % (check.name, check.link) for check in checks if cli.failing(check.bucket)]
        if failed:
            cli.fail("CI is red on %s: %s. Nothing was tagged." % (where, ", ".join(failed)))
        running = [check.name for check in checks if check.bucket == host.PENDING]
        if not running and (checks or not starts):
            return
        if not checks and time.monotonic() - since > cli.CI_STARTS_MINUTES * 60:
            cli.fail("CI has not started on %s, the last commit on %s, in %d minutes. Nothing was tagged."
                     % (commit[:8], where, cli.CI_STARTS_MINUTES))
        if not has_said:
            print("CI %s on %s. Waiting for it. Ctrl-C stops, and nothing is tagged yet." % (
                "still runs %s" % ", ".join(running) if running else "has not started", where), flush=True)
            has_said = True
        time.sleep(cli.CI_ASKED_SECONDS)


def make_tag(project: Place, version: str, base_commit: str, changes: List[str]) -> str:
    """Returns the commit that has the tag now."""
    try:
        commit = release_commit(project.checkout, version, base_commit)
    except releases.GitFailed as failure:
        cli.fail("nothing was tagged: %s" % failure)
    signs = lib.git(["config", "--type=bool", "--get", "tag.gpgSign"], project.checkout)[1] == "true"
    if signs:
        print("Your git signs tags. Waiting for you to approve the signature\u2026", flush=True)
    with tempfile.NamedTemporaryFile("w", suffix=".md") as body:
        body.write("%s\n\n%s\n" % (version, "\n".join("- " + change for change in changes)))
        body.flush()
        # A note may start with `#`, which git would take for a comment.
        code, _output, errors = lib.read(["git", "tag", "-a", version, "-F", body.name, "--cleanup=whitespace", commit],
                                         cwd=project.checkout, timeout=SIGNING_SECONDS if signs else 600)
    if code == 0:
        return commit
    if not signs:
        cli.fail("nothing was tagged: `git tag` failed: %s" % lib.tail(errors))
    cli.fail("nothing was tagged, because the tag was not signed%s\nRun the same command again and approve the signature, "
             "or have git leave tags unsigned: git config --global tag.gpgSign false"
             % (" within a minute." if code == lib.TIMED_OUT else ": " + lib.tail(errors)))


def release_commit(checkout: str, version: str, base_commit: str) -> str:
    """A commit on top of `base_commit` whose files give the version, or that commit itself when they do already. It is
    made beside the checkout, in an index of its own."""
    changed = releases.with_version(checkout, base_commit, version)
    if not changed:
        return base_commit
    with tempfile.TemporaryDirectory() as scratch:
        environment = dict(os.environ, GIT_INDEX_FILE=os.path.join(scratch, "index"))

        def git(*args: str, text: Optional[str] = None) -> str:
            return releases.git(checkout, *args, text=text, env=environment).strip()

        git("read-tree", base_commit)
        for path, text in changed.items():
            mode = git("ls-files", "--stage", "--", path).split()[0]
            blob = git("hash-object", "-w", "--stdin", text=text)
            git("update-index", "--cacheinfo", "%s,%s,%s" % (mode, blob, path))
        return git("commit-tree", git("write-tree"), "-p", base_commit, "-m", "Release " + version)


def push_tag(project: Place, version: str) -> None:
    try:
        git_access.run(["push", "origin", "refs/tags/" + version], project.checkout)
    except git_access.Failure as failure:
        cli.fail("%s %s is tagged on this Mac, but the tag is not on origin. Run the same command again to push it.\n%s"
                 % (project.name, version, failure))


# Publishing


def cmd_publish(args) -> None:
    for_the_person("publish")
    if not lib.ROOT and not cli.at_a_terminal():
        cli.fail("publish works only at a terminal, where a person can answer. Nothing was run.")
    project = place(args.project)
    if project_settings.published(project.name, project.checkout) == args.version:
        cli.fail("%s %s is published already. Nothing was run." % (project.name, args.version))
    commit = tag_it(project, args.version, args.commit, publishes=True)
    command = releases.publish_command(project.checkout, commit) or cli.fail(
        "%s %s has no publish command. Nothing was run." % (project.name, args.version))
    print("Publishing %s %s: %s" % (project.name, args.version, command), flush=True)
    # The command may replace the very files that this program runs from, so from here on nothing may be imported.
    if run_at_tag(project, args.version, commit, command) != 0:
        sys.exit("%s %s is not published yet. To go on with the same version: suede publish %s"
                 % (project.name, args.version, project.name))
    project_settings.set_published(project.name, project.checkout, args.version)
    print("\u2713 %s %s is published." % (project.name, args.version))


def run_at_tag(project: Place, tag: str, commit: str, command: str) -> int:
    """Runs the command, on this terminal, in a clone of the tag that is thrown away; returns its exit code."""
    with tempfile.TemporaryDirectory(prefix="suede-publish-") as scratch:
        folder = os.path.join(scratch, os.path.basename(project.checkout))
        cli.must(["git", "clone", "--quiet", "--shared", "--branch", tag, "-c", "advice.detachedHead=false",
                  project.checkout, folder])
        if cli.must(["git", "rev-parse", "HEAD"], cwd=folder) != commit:
            cli.fail("the tag %s moved just now. Nothing was run." % tag)
        origin = cli.must(["git", "config", "--get", "remote.origin.url"], cwd=project.checkout)
        cli.must(["git", "remote", "set-url", "origin", origin], cwd=folder)
        # Ctrl-C reaches the command too, which may have something to say. This one waits for it.
        before = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            return subprocess.Popen(command, cwd=folder, shell=True,
                                    env=dict(os.environ, SUEDE_RELEASE=versions.plain(tag))).wait()
        finally:
            signal.signal(signal.SIGINT, before)


def stoppable(command):
    """Ctrl-C before the publish command runs, such as while CI is waited for."""
    def run(args) -> None:
        try:
            command(args)
        except KeyboardInterrupt:
            print("\nStopped.")
            sys.exit(STOPPED)
    return run


def register(add) -> None:
    releasing = add("release", stoppable(cmd_release), "tag what is on the base branch; `suede release` of the npm "
                                                       "package picks the version")
    publishing = add("publish", stoppable(cmd_publish), "release, then run the project's own publish command; `suede "
                                                        "publish` of the npm package picks the version and asks")
    for command in (releasing, publishing):
        command.add_argument("project")
        command.add_argument("version")
        command.add_argument("--commit", required=True, help="the commit that the person was shown: the last one on the "
                                                             "base branch, or that of the tag to go on with")
