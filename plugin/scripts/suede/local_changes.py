"""The uncommitted files of a checkout that stop git from moving it on to a merged commit. Nothing here removes or
replaces one of them. Those that are byte for byte what the merge brings are noted in git's index as such, and for the
others there is a command that the person can run."""
import os
import shlex
import subprocess
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from . import lib

LINK, EXECUTABLE = "120000", "100755"


class Entry(NamedTuple):
    """A file as git holds it."""
    mode: str
    blob: str


class InTheWay(NamedTuple):
    path: str
    is_tracked: bool
    brought: Optional[Entry]  # the file in the merge, where the one on disk is the same


def found(checkout: str, merged: str) -> List[InTheWay]:
    """The files that git would have to overwrite to move `checkout` from HEAD to its descendant `merged`. None while a
    conflict is not settled, which stops git whatever else there is."""
    index = _index(checkout)
    if index is None:
        return []
    edited, announced = set(_names(checkout, ["diff", "--name-only"])), _announced(checkout)
    blocking, new = [], {}
    for path, (before, after) in _brought(checkout, merged).items():
        held = None if path in announced else index.get(path)
        if held == after:
            continue
        if held is None and before is None:
            new[_highest_file(checkout, path)] = path, after
        elif held != before:
            blocking.append(InTheWay(path, True, None))
        elif path in edited and _exists(checkout, path):
            blocking.append(InTheWay(path, True, after if _is_same(checkout, merged, path, after) else None))
    for place in _untracked(checkout, [each for each in new if _exists(checkout, each)]):
        path, after = new[place]
        is_same = place == path and _is_same(checkout, merged, path, after)
        blocking.append(InTheWay(place, False, after if is_same else None))
    return sorted(blocking)


def take(checkout: str, identical: List[InTheWay]) -> None:
    """Has the index hold these files as the merge brings them, so that git sees nothing to overwrite."""
    for each in identical:
        lib.git(["update-index", "--add", "--cacheinfo", "%s,%s,%s" % (each.brought + (each.path,))], checkout)


def put_back(checkout: str, identical: List[InTheWay]) -> None:
    """The index as it was before `take`."""
    lib.git(["--literal-pathspecs", "reset", "--quiet", "HEAD", "--"] + [each.path for each in identical], checkout)


def way_out(checkout: str, merged: str, blocking: List[InTheWay]) -> str:
    """The command that brings the checkout to `merged` and keeps every version of every file, and what to know of it."""
    git = "git -C %s " % shlex.quote(checkout)
    commit = lib.git(["rev-parse", "--short=7", merged], checkout)[1]
    announced = [shlex.quote(name) for name in _announced(checkout)]
    moves = {each.path: _free_name(checkout, each.path, commit) for each in blocking if not each.is_tracked}
    notes = ["Your own copy of %s is then %s." % move for move in moves.items()]
    stash, unstash = [], []
    if any(each.is_tracked for each in blocking):
        staged_and_edited = sorted(set(_names(checkout, ["diff", "--name-only"]))
                                   & set(_names(checkout, ["diff", "--cached", "--name-only"])))
        stash, unstash = [git + "stash"], [git + ("stash apply" if staged_and_edited else "stash pop")]
        if staged_and_edited:
            notes.append("The stash stays, because it alone has what you staged of %s before you edited it again."
                         % ", ".join(staged_and_edited))
        notes.append("If the last step reports a conflict, your versions are still in the stash: settle the files that "
                     "it names, `git add` them, then run `%sstash drop`." % git)
    steps = [git + "reset --quiet -- " + " ".join(announced)] if announced else []
    steps += stash
    steps += ["mv -n %s %s" % tuple(shlex.quote(os.path.join(checkout, name)) for name in move)
              for move in moves.items()]
    steps += [git + "merge --ff-only " + shlex.quote(merged)] + unstash
    return "\n".join("  " + line for line in ["run: " + " && ".join(steps)] + notes)


def _names(checkout: str, args: List[str]) -> List[str]:
    """What git lists, each name exactly as it is."""
    return lib.read(["git", "--literal-pathspecs", args[0], "-z"] + args[1:], cwd=checkout)[1].split("\0")[:-1]


def _announced(checkout: str) -> List[str]:
    """The files of `git add --intent-to-add`. Git holds nothing of them yet, and stashes nothing while there are any."""
    return _names(checkout, ["diff", "--name-only", "--diff-filter=A"])


def _index(checkout: str) -> Optional[Dict[str, Entry]]:
    """None while a conflict is not settled."""
    held = {}
    for line in _names(checkout, ["ls-files", "--stage"]):
        facts, path = line.split("\t", 1)
        mode, blob, stage = facts.split()
        if stage != "0":
            return None
        held[path] = Entry(mode, blob)
    return held


def _brought(checkout: str, merged: str) -> Dict[str, Tuple[Optional[Entry], Optional[Entry]]]:
    """Each file that differs between HEAD and `merged`, as either has it."""
    words = _names(checkout, ["diff-tree", "-r", "--no-renames", "HEAD", merged])
    files = {}
    for facts, path in zip(words[::2], words[1::2]):
        old_mode, new_mode, old, new, status = facts.lstrip(":").split()
        files[path] = (None if status == "A" else Entry(old_mode, old), None if status == "D" else Entry(new_mode, new))
    return files


def _exists(checkout: str, path: str) -> bool:
    return os.path.lexists(os.path.join(checkout, path))


def _highest_file(checkout: str, path: str) -> str:
    """The file or link on disk that stands where `path` needs a folder, or else `path`."""
    parts = path.split("/")
    for count in range(1, len(parts)):
        folder = os.path.join(checkout, *parts[:count])
        if os.path.lexists(folder) and (os.path.islink(folder) or not os.path.isdir(folder)):
            return "/".join(parts[:count])
    return path


def _untracked(checkout: str, places: List[str]) -> Set[str]:
    """Those of `places` that are, or as a folder hold, a file that git does not track, an ignored one too."""
    listed = _names(checkout, ["ls-files", "--others", "--"] + places) + _announced(checkout) if places else []
    return {place for place in places if any(name == place or name.startswith(place + "/") for name in listed)}


def _is_same(checkout: str, merged: str, path: str, brought: Optional[Entry]) -> bool:
    """Whether the disk has what git would write there."""
    if brought is None:
        return False
    place = os.path.join(checkout, path)
    if brought.mode == LINK:
        return os.path.islink(place) and os.fsencode(os.readlink(place)) == _content(checkout, ["blob", brought.blob])
    if os.path.islink(place) or not os.path.isfile(place) \
            or bool(os.stat(place).st_mode & 0o100) != (brought.mode == EXECUTABLE):
        return False
    with open(place, "rb") as handle:
        return handle.read() == _content(checkout, ["--filters", "%s:%s" % (merged, path)])


def _content(checkout: str, what: List[str]) -> bytes:
    return subprocess.run(["git", "cat-file"] + what, cwd=checkout, check=True, stdout=subprocess.PIPE).stdout


def _free_name(checkout: str, path: str, commit: str) -> str:
    name = wanted = "%s.before-%s" % (path, commit)
    number = 2
    while _exists(checkout, name):
        name, number = "%s-%d" % (wanted, number), number + 1
    return name
