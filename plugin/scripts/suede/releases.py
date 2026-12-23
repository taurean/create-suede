"""What a project has released, and what of it is out yet, as its git repository and Suede's records tell. Nothing here
asks a remote or changes anything. `release.py` has the commands."""
import json
import os
import re
import subprocess
from typing import Dict, List, NamedTuple, Optional

from . import project_settings, versions

# How often a file gives the project's own version, ahead of any dependency's.
VERSION_FIELDS = {"package.json": 1, "package-lock.json": 2}


class GitFailed(Exception):
    pass


def git(checkout: str, *args: str, text: Optional[str] = None, env: Optional[Dict[str, str]] = None) -> str:
    """What git prints, byte for byte, so that a file read here can be written back unchanged. A worker can write to the
    repository, so a replacement that it registered for a commit or a file does not count."""
    done = subprocess.run(["git", "--no-replace-objects"] + list(args), cwd=checkout, env=env,
                          input=None if text is None else text.encode("utf-8", "surrogateescape"),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode != 0:
        raise GitFailed("`git %s` failed: %s" % (args[0], done.stderr.decode("utf-8", "replace").strip()))
    return done.stdout.decode("utf-8", "surrogateescape")


def file_at(checkout: str, commit: str, path: str) -> Optional[str]:
    """The text of a file, or None when the commit has no such file."""
    # `<object> blob <size>`, the text and a line end; or `<name> missing`.
    header, _, text = git(checkout, "cat-file", "--batch", text="%s:%s\n" % (commit, path)).partition("\n")
    return text[:-1] if " blob " in header else None


def commit_of(checkout: str, tag: str) -> str:
    return git(checkout, "rev-parse", "--verify", "refs/tags/%s^{commit}" % tag).strip()


def tags(checkout: str) -> List[str]:
    return git(checkout, "tag", "--list").splitlines()


def changes_since(checkout: str, commit: str, last: Optional[str]) -> List[str]:
    """One line for each change that merged since the release `last`, newest first."""
    since = ["^refs/tags/" + last] if last else []
    return git(checkout, "log", "--first-parent", "--format=%s", commit, *since).splitlines()


def publish_command(checkout: str, commit: str) -> Optional[str]:
    """The project's own command that puts a release out, as `suede.json` at the commit has it."""
    try:
        contract = json.loads(file_at(checkout, commit, "suede.json") or "{}")
    except ValueError:
        return None
    commands = contract.get("commands") if isinstance(contract, dict) else None
    command = commands.get("publish") if isinstance(commands, dict) else None
    return command.strip() or None if isinstance(command, str) else None


def with_version(checkout: str, commit: str, version: str) -> Dict[str, str]:
    """The files that differ from those of `commit` once they give `version`, with their text."""
    texts = {path: file_at(checkout, commit, path) for path in VERSION_FIELDS}
    old = versions.manifest(texts["package.json"]).version
    if not old:
        return {}
    field = re.compile(r'("version"\s*:\s*)"%s"' % re.escape(old))
    changed = {}
    for path, count in VERSION_FIELDS.items():
        text = texts[path]
        updated = text and field.sub(r'\g<1>"%s"' % versions.plain(version), text, count=count)
        if updated and updated != text:
            changed[path] = updated
    return changed


def is_on(checkout: str, commit: str, base: str) -> bool:
    return not git(checkout, "rev-list", "--max-count=1", commit, "^" + base)


def is_of_the_base(checkout: str, tag: str, base: str) -> bool:
    """Whether the tag holds what merged into `base`: its commit is there, or is a child of one there that differs from
    it only in the version fields."""
    commit = commit_of(checkout, tag)
    if is_on(checkout, commit, base):
        return True
    parents = git(checkout, "rev-list", "--parents", "--max-count=1", commit).split()[1:]
    if len(parents) != 1 or not is_on(checkout, parents[0], base):
        return False
    changed = git(checkout, "diff-tree", "-r", "--no-renames", parents[0], commit).splitlines()
    expected = with_version(checkout, parents[0], tag)
    # Each line is `:<mode> <mode> <blob> <blob> <status>\t<path>`.
    return {line.split("\t", 1)[1] for line in changed} == set(expected) \
        and all(line[1:7] == line[8:14] for line in changed) \
        and all(file_at(checkout, commit, path) == text for path, text in expected.items())


def is_unfinished(name: str, checkout: str, tag: str) -> bool:
    """Whether the release has a publish command that never came to its end on this Mac."""
    return publish_command(checkout, commit_of(checkout, tag)) is not None \
        and project_settings.published(name, checkout) != tag


class Waiting(NamedTuple):
    """What of a project is not out yet."""
    changes: int  # merged since the newest release
    unfinished: Optional[str]  # the newest release, when it was tagged and not published


def waiting(name: str, checkout: str, base_ref: str) -> Optional[Waiting]:
    """As this Mac knows `base_ref`; None when all is out or the project has no publish command."""
    try:
        last = versions.newest(tags(checkout))
        unfinished = last if last and is_unfinished(name, checkout, last) else None
        if not unfinished and not publish_command(checkout, base_ref):
            return None
        changes = len(changes_since(checkout, base_ref, last))
    except GitFailed:  # a repository without a commit
        return None
    return Waiting(changes, unfinished) if changes or unfinished else None
