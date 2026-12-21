"""`~/Developer/@home`, where a person runs Suede and keeps what they write for it. Suede replaces `suede.md` there and
adds what is missing; every other word is the person's."""
import hashlib
import itertools
import os
import re
from typing import Dict, List, Optional

from . import lib

INSTRUCTIONS = "suede.md"
IMPORT_LINE = "@" + INSTRUCTIONS
PREFERENCES = "preferences.md"
FIRST_LINE = "<!-- Suede replaces this file on every update. Your own instructions go in CLAUDE.md. sha256:%s -->"
STAMPED = re.compile(FIRST_LINE.replace("%s", "([0-9a-f]{64})"))
MECHANICS = "## Suede mechanics"


def path_of(name: str) -> str:
    return os.path.join(lib.AT_HOME, name)


def exists() -> bool:
    return os.path.isdir(lib.AT_HOME)


def is_suede_home_checkout() -> bool:
    return os.path.isfile(path_of("plugin/scripts/suede/cli.py"))


def shipped(source: str, name: str) -> str:
    return lib.read_if_there(os.path.join(source, "templates", "at-home", name))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def stamped(instructions: str) -> str:
    return FIRST_LINE % digest(instructions) + "\n" + instructions


def is_as_suede_wrote_it(text: str) -> bool:
    first, _, rest = text.partition("\n")
    stamp = STAMPED.fullmatch(first)
    return bool(stamp) and stamp.group(1) == digest(rest)


def default_preferences(source: str) -> str:
    text = lib.read_if_there(os.path.join(source, "machine", "user-claude.md"))
    return text.partition(MECHANICS)[0].rstrip() + "\n"


def memory(source: str) -> str:
    """What Suede puts in the user memory: the person's preferences, then Suede's own mechanics."""
    preferences = lib.read_if_there(path_of(PREFERENCES))
    if preferences is None:
        preferences = default_preferences(source)
    text = lib.read_if_there(os.path.join(source, "machine", "user-claude.md"))
    return preferences.strip() + "\n\n" + "".join(text.partition(MECHANICS)[1:]).strip()


def name_for_edited(text: str) -> str:
    """Where the person's version of `suede.md` is kept: a free name, or the one that a stopped run gave it."""
    names = itertools.chain(["suede.edited.md"], ("suede.edited.%d.md" % number for number in itertools.count(2)))
    return next(name for name in names if lib.read_if_there(path_of(name)) in (None, text))


def lacks_import(text: str) -> bool:
    return IMPORT_LINE not in map(str.strip, text.splitlines())


def with_missing_lines(text: Optional[str], lines: List[str]) -> str:
    text = text or ""
    missing = [line for line in lines if line not in map(str.strip, text.splitlines())]
    return text + ("\n" if missing and text and not text.endswith("\n") else "") + "".join(
        line + "\n" for line in missing)


def new_texts(source: str, setting_up: bool) -> Dict[str, str]:
    """The files of `@home` to write, in this order, each with its whole new text."""
    texts = {}
    old, new = lib.read_if_there(path_of(INSTRUCTIONS)), stamped(shipped(source, INSTRUCTIONS))
    if old != new:
        if old is not None and not is_as_suede_wrote_it(old):
            texts[name_for_edited(old)] = old
        texts[INSTRUCTIONS] = new
    if setting_up:
        own = lib.read_if_there(path_of("CLAUDE.md"))
        if own is None:
            texts["CLAUDE.md"] = shipped(source, "CLAUDE.md")
        elif lacks_import(own):
            texts["CLAUDE.md"] = IMPORT_LINE + "\n" + ("\n" + own if own else "")
        if lib.read_if_there(path_of(PREFERENCES)) is None:
            texts[PREFERENCES] = default_preferences(source)
    # npm leaves out a file that is named `.gitignore`.
    texts[".gitignore"] = with_missing_lines(lib.read_if_there(path_of(".gitignore")),
                                             shipped(source, "gitignore").splitlines())
    return texts


def changes(source: str, setting_up: bool) -> Dict[str, str]:
    """Those of `new_texts` that are not there yet."""
    return {name: text for name, text in new_texts(source, setting_up).items()
            if lib.read_if_there(path_of(name)) != text}


def needs_briefs(setting_up: bool) -> bool:
    return setting_up and not os.path.isdir(path_of("briefs"))


def write(texts: Dict[str, str], briefs: bool) -> None:
    for name, text in texts.items():
        lib.replace_file(path_of(name), text)
    if briefs:
        os.makedirs(path_of("briefs"), exist_ok=True)
