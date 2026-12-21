"""`suede notes`: what has merged in a project since its last release."""
from . import cli, lib, projects, versions


def cmd_notes(args) -> None:
    checkout = projects.listed(args.project)
    if not lib.repo_root(checkout):
        cli.fail("%s has no repository at %s" % (args.project, lib.shown(checkout)))
    contract = lib.load_contract(checkout)
    if lib.git(["remote", "get-url", "origin"], checkout)[0] == 0:
        cli.must(["git", "fetch", "--quiet", "--tags", "origin", lib.protected_branches(contract)[0]], cwd=checkout)
    last = versions.newest(cli.must(["git", "tag", "--list"], cwd=checkout).splitlines())
    changes = cli.must(["git", "log", "--first-parent", "--format=- %s", lib.base_ref(checkout, contract)]
                       + (["^" + last] if last else []), cwd=checkout)
    print(changes or "No notes yet. Merging a task adds one.")


def register(add) -> None:
    add("notes", cmd_notes, "print one line for each change that merged since the last release").add_argument("project")
