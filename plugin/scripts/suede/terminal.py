"""The line in a person's shell startup file that loads `machine/suede.sh`, so that `suede` can change the folder."""
import json
import os
import shlex
from typing import Optional

from . import answers, cli, installation, lib

ON, OFF = "on", "off"
BASH_FILES = (".bash_profile", ".bash_login", ".profile")


def line() -> str:
    """It starts no program, and does nothing once the locked copy is gone."""
    path = shlex.quote(os.path.join(installation.LOCK_ROOT, "machine", "suede.sh"))
    return "if [ -r %s ]; then . %s; fi # added by suede" % (path, path)


def startup_file() -> Optional[str]:
    """The file that a new terminal of this person reads, or None for a shell that the function is not for."""
    shell = os.path.basename(os.environ.get("SHELL", ""))
    if shell == "zsh":
        return os.path.join(os.environ.get("ZDOTDIR") or lib.HOME, ".zshrc")
    if shell == "bash":
        files = [os.path.join(lib.HOME, name) for name in BASH_FILES]
        return next(filter(os.path.exists, files), files[0])
    return None


def without_line(text: str) -> str:
    return "".join(kept for kept in text.splitlines(keepends=True) if kept.rstrip("\r\n") != line())


def turn_on() -> str:
    path = startup_file() or cli.fail("the function that moves your terminal is for zsh and bash, and your shell is %s. "
                                      "Nothing was changed." % (os.environ.get("SHELL") or "not known"))
    text = lib.read_if_there(path) or ""
    if line() not in text.splitlines():
        lib.replace_file(path, text + ("\n" if text and not text.endswith("\n") else "") + line() + "\n")
    answers.write(dict(answers.read(), terminal=ON, startup_file=path))
    return path


def turn_off() -> Optional[str]:
    """Takes the line out of the file it was put in, which may not be the one that this shell reads."""
    chosen = answers.read()
    path = chosen.get("startup_file") or startup_file()
    text = path and lib.read_if_there(path)
    if text and without_line(text) != text:
        lib.replace_file(path, without_line(text))
    else:
        path = None
    chosen.pop("startup_file", None)
    answers.write(dict(chosen, terminal=OFF))
    return path


def cmd_terminal(args) -> None:
    if args.action == "where":
        path = startup_file()
        print(json.dumps({"file": path and lib.shown(path)}))
        return
    cli.person_only("config terminal")
    if args.action == ON:
        print("\u2713 %s loads it now. It works in each terminal you open from here on." % lib.shown(turn_on()))
        return
    path = turn_off()
    print("\u2713 Took the line out of %s." % lib.shown(path) if path else
          "\u2713 `suede` prints the `cd` command, and changes no folder.")


def register(add) -> None:
    moving = add("terminal", cmd_terminal, "whether `suede start` and `suede go` move the person's terminal; `suede "
                                           "config terminal` asks for it")
    moving.add_argument("action", choices=[ON, OFF, "where"])
