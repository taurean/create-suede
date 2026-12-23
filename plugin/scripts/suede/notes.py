"""`suede notes`: what has merged in a project since its last release."""
import json

from . import cli, lib, release, releases, versions


def cmd_notes(args) -> None:
    project = release.place(args.project)
    if args.json:
        print(json.dumps(release.next_release(project)))
        return
    checkout = project.checkout
    if lib.origins(checkout):
        cli.with_origin(["fetch", "--tags", "origin", project.base], checkout)
    base = lib.base_ref(checkout, {"protected_branches": [project.base]})
    changes = releases.changes_since(checkout, base, versions.newest(releases.tags(checkout)))
    print("\n".join("- " + change for change in changes) or "No notes yet. Merging a task adds one.")


def register(add) -> None:
    listing = add("notes", cmd_notes, "print one line for each change that merged since the last release")
    listing.add_argument("project")
    listing.add_argument("--json", action="store_true", help="also the last release and what the next one would hold")
