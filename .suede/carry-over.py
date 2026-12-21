#!/usr/bin/env python3
"""Copies Suede's own files from a suede-home checkout into this repository, with private names replaced.

It reads the commit that the checkout has as origin/main, never the files lying in the checkout; run `git fetch`
there first. Then it prints each path that differs, is missing here or is extra here, and exits 1 if there is any.
With --check it only does that, and writes nothing.

It never writes the files that were changed on purpose here. It names each of those whose fix in suede-home since the
last carry-over is still to be made here "by hand". The last carry-over is the commit in .suede/carried-from, which a
run without --check brings up to date.
"""
import argparse
import io
import os
import subprocess
import sys
import zipfile
from typing import Dict, List, NamedTuple, NoReturn, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CARRIED = ("bin/", "machine/", "plugin/", "policy/", "templates/", "tests/", ".claude-plugin/marketplace.json",
           "IMPOSSIBLE.md")
CARRIED_FROM = os.path.join(ROOT, ".suede", "carried-from")
FROM_THE_PACKAGE = "Suede comes from the npm package here, with the commands a person types, and from a checkout there"
CHANGED_HERE = {path: FROM_THE_PACKAGE for path in (
    ".claude-plugin/marketplace.json",
    "bin/suede",
    "machine/gitleaks.toml",
    "machine/settings.user.json",
    "machine/suede.sh",
    "plugin/scripts/suede/answers.py",
    "plugin/scripts/suede/backup.py",
    "plugin/scripts/suede/cli.py",
    "plugin/scripts/suede/finish.py",
    "plugin/scripts/suede/gate.py",
    "plugin/scripts/suede/guard.py",
    "plugin/scripts/suede/home.py",
    "plugin/scripts/suede/installation.py",
    "plugin/scripts/suede/lib.py",
    "plugin/scripts/suede/night.py",
    "plugin/scripts/suede/overview.py",
    "plugin/scripts/suede/project_settings.py",
    "plugin/scripts/suede/projects.py",
    "plugin/scripts/suede/release.py",
    "plugin/scripts/suede/removal.py",
    "plugin/scripts/suede/secret_files.py",
    "plugin/scripts/suede/terminal.py",
    "plugin/scripts/suede/versions.py",
    "plugin/scripts/suede/worktrees.py",
    "templates/at-home/CLAUDE.md",
    "templates/at-home/gitignore",
    "tests/__init__.py",
    "tests/github.py",
    "tests/mac.py",
    "tests/machine.py",
    "tests/run.py",
    "tests/stand-ins/gh",
    "tests/stand-ins/terminal",
    "tests/stand-ins/terminal-shim.mjs",
    "tests/test_backup.py",
    "tests/test_cli.py",
    "tests/test_doctor.py",
    "tests/test_finish.py",
    "tests/test_gate_workflow.py",
    "tests/test_guard.py",
    "tests/test_installation.py",
    "tests/test_lsp.py",
    "tests/test_overview.py",
    "tests/test_project_registry.py",
    "tests/test_projects.py",
    "tests/test_pull_project.py",
    "tests/test_release.py",
    "tests/test_root.py",
    "tests/test_sandboxed.py",
    "tests/test_setup.py",
    "tests/test_update.py",
)}
# Written here from a file there that has another path.
MADE_FROM = {"templates/at-home/suede.md": "CLAUDE.md"}
INVENTED_BRIEF = "covers the same cases with the invented brief"
INTENDED_DIFFERENCES = {
    "machine/user-claude.md": "a neutral version of the owner's personal text",
    "tests/brief_pane/fixtures/suede-home-ios-sim-tester.md": "a real brief, which stays private",
    "tests/brief_pane/fixtures/parcel-shelf-label-printer.md": "the invented brief that replaces it",
    "tests/brief_pane/brief-pane.test.tsx": INVENTED_BRIEF,
    "tests/test_brief_pane.py": INVENTED_BRIEF,
    "tests/test_carry_over.py": "tests this script, which exists only here",
    "tests/test_split_by_suite.py": "tests .suede/test-scoped.py, which exists only here",
}

Names = List[Tuple[bytes, bytes]]


class File(NamedTuple):
    content: bytes
    executable: bool


def fail(message: str) -> NoReturn:
    sys.exit("carry-over: " + message)


def read_names(path: str) -> Names:
    """The `old=new` pairs in the file at `path`. A complaint about a line gives its number and never its text."""
    try:
        with open(path, "rb") as handle:
            lines = handle.read().splitlines()
    except OSError as error:
        fail("cannot read the names file %s: %s" % (path, error.strerror))
    names = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        old, equals, new = line.partition(b"=")
        if not old or not equals:
            fail("line %d of the names file is not `old=new`" % number)
        names.append((old, new))
    if not names:
        fail("the names file %s is empty" % path)
    return names


def git(folder: str, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", folder] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        fail("`git %s` failed in %s: %s" % (args[0], folder, proc.stderr.decode(errors="replace").strip()))
    return proc.stdout


def is_carried(path: str) -> bool:
    return path.startswith(CARRIED) and not any(path in listed for listed in (INTENDED_DIFFERENCES, CHANGED_HERE,
                                                                              MADE_FROM))


def to_carry_by_hand(home: str, commit: str) -> List[str]:
    """The files changed here, or made from another file there, whose original has changed in suede-home since the last
    carry-over."""
    with open(CARRIED_FROM) as handle:
        last = handle.read().strip()
    originals = {**{path: path for path in CHANGED_HERE}, **{there: here for here, there in MADE_FROM.items()}}
    changed = git(home, "diff", "--name-only", "--no-renames", "-z", last, commit, "--", *originals)
    return sorted(originals[path] for path in changed.decode().split("\0") if path)


def replaced(content: bytes, names: Names) -> bytes:
    for old, new in names:
        content = content.replace(old, new)
    return content


def files_at(home: str, commit: str, names: Names) -> Dict[str, File]:
    files = {}
    with zipfile.ZipFile(io.BytesIO(git(home, "archive", "--format=zip", commit))) as archive:
        for member in archive.infolist():
            if not member.is_dir() and is_carried(member.filename):
                path = replaced(member.filename.encode(), names).decode()
                mode = member.external_attr >> 16
                files[path] = File(replaced(archive.read(member), names), bool(mode & 0o100))
    return files


def paths_here(*which: str) -> List[str]:
    listed = git(ROOT, "ls-files", "-z", *which).decode().split("\0")
    return [path for path in listed if is_carried(path) and os.path.exists(os.path.join(ROOT, path))]


def read_here(path: str) -> File:
    full = os.path.join(ROOT, path)
    with open(full, "rb") as handle:
        return File(handle.read(), os.access(full, os.X_OK))


def differences(wanted: Dict[str, File]) -> Dict[str, str]:
    here = set(paths_here("--cached", "--others", "--exclude-standard"))
    found = {path: "missing" for path in set(wanted) - here}
    found.update({path: "extra" for path in here - set(wanted)})
    found.update({path: "differs" for path in here.intersection(wanted) if read_here(path) != wanted[path]})
    return found


def copy(wanted: Dict[str, File]) -> None:
    """Writes what is missing or differs, and removes what is extra. An extra file that git does not track stays,
    because nothing could bring it back."""
    tracked = paths_here("--cached")
    for path, kind in sorted(differences(wanted).items()):
        full = os.path.join(ROOT, path)
        if kind != "extra":
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as handle:
                handle.write(wanted[path].content)
            os.chmod(full, 0o755 if wanted[path].executable else 0o644)
            print("copied   " + path)
        elif path in tracked:
            os.remove(full)
            print("removed  " + path)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="intended differences, which it neither copies nor reports:\n" + "\n".join(
            "  %s: %s" % item for item in INTENDED_DIFFERENCES.items())
        + "\nchanged here, which it does not copy, and names when suede-home changes them:\n" + "\n".join(
            "  %s: %s" % item for item in CHANGED_HERE.items())
        + "\nmade from another file there, and treated the same:\n" + "\n".join(
            "  %s: from %s" % item for item in MADE_FROM.items()))
    parser.add_argument("home", metavar="<suede-home checkout>")
    parser.add_argument("--names", metavar="<file>", required=True,
                        help="the private list of names to replace: one `old=new` per line, applied in order")
    parser.add_argument("--check", action="store_true", help="write nothing")
    args = parser.parse_args()
    names = read_names(args.names)
    commit = git(args.home, "rev-parse", "--verify", "origin/main^{commit}").decode().strip()
    wanted = files_at(args.home, commit, names)
    by_hand = to_carry_by_hand(args.home, commit)
    if not args.check:
        copy(wanted)
        with open(CARRIED_FROM, "w") as handle:
            handle.write(commit + "\n")
    left = differences(wanted)
    for path, kind in sorted(left.items()):
        print("%-8s %s" % (kind, path))
    for path in by_hand:
        print("by hand  " + path)
    print("%d differences from suede-home's origin/main at %s, besides the intended ones that --help lists"
          % (len(left) + len(by_hand), commit))
    return 1 if left or by_hand else 0


if __name__ == "__main__":
    sys.exit(main())
