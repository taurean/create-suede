"""The two steps of `suede move` that need Suede's own files and records. `src/move-project.ts` does the rest, as the
person: it asks, pushes and changes `origin`."""
import json
import os
import re

from . import audit, cli, host_choice, lib
from .installation import read_text

ON_GITHUB = r'"%s"\s*:\s*"%s"' % (host_choice.SETTING, host_choice.GITHUB)


def cmd_move_files(args) -> None:
    """Writes the files that a project on Tangled needs into `folder`, beside those of them that it has."""
    cli.person_only("move")
    folder, templates = args.folder, os.path.join(cli.SOURCE_ROOT, "templates")
    contract = os.path.join(folder, lib.CONTRACT_FILE)
    cli.install_file(os.path.join(templates, "suede.json"), contract, overwrite=False)
    text = read_text(contract)
    settled = with_name(without_github(text), args.project)
    if settled != text:
        with open(contract, "w") as handle:
            handle.write(settled)
    cli.install_tangled_files(folder, templates, overwrite=False)
    cli.install_file(os.path.join(lib.SCRIPTS, "suede", "checks.py"), os.path.join(folder, ".suede", "checks.py"))
    cli.ignore_worktrees(folder)


def without_github(text: str) -> str:
    """Without the setting that keeps a project on GitHub. `origin` says it both ways, there and back."""
    return re.sub(r"{0}\s*,\s*|,\s*{0}|{0}".format(ON_GITHUB), "", text, count=1)


def with_name(text: str, name: str) -> str:
    """The repository may be called something else, and a project without a name of its own would take that one."""
    if re.search(r'"project"\s*:\s*"[^"]', text):
        return text
    named = '"project": "%s"' % name
    unnamed = re.compile(r'"project"\s*:\s*""')
    if unnamed.search(text):
        return unnamed.sub(named, text, count=1)
    return text.replace("{", "{\n  %s%s" % (named, "," if json.loads(text) else ""), 1)


def cmd_moved(args) -> None:
    """Sets up what is not in the repository, once `origin` is Tangled."""
    cli.person_only("move")
    checkout = lib.main_checkout(args.folder)
    cli.install_hooks(checkout, overwrite=False)
    cli.register_project(checkout)
    base = lib.protected_branches(lib.load_contract(checkout))[0]
    audit.mark(lib.root_key(checkout), cli.must(["git", "rev-parse", "origin/" + base], cwd=checkout))
