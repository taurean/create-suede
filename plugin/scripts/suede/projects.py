"""The person's list of projects: `suede add` and `suede remove`, and what `suede config` keeps for each project."""
import json
import os

from . import cli, lib, overview, project_settings, versions


def listed(name: str) -> str:
    """The main checkout of a project on the list, or of the one in this folder."""
    projects = cli.read_projects()
    here = overview.standing_in(projects)
    if here:
        projects.setdefault(*here)
    return projects.get(name) or cli.fail("No project called %s. Try suede list." % name)


def cmd_add(args) -> None:
    cli.person_only("add")
    checkout = lib.main_checkout(os.path.realpath(os.path.expanduser(args.folder)))
    if not checkout:
        cli.fail("%s is not in a git repository; nothing was added" % args.folder)
    if os.path.realpath(checkout) == os.path.realpath(lib.AT_HOME):
        cli.fail("%s is Suede's own folder, which `suede go home` opens; nothing was added" % lib.shown(checkout))
    name, projects = lib.project_name(checkout), cli.read_projects()
    held = projects.get(name)
    if held and held != checkout and os.path.isdir(held):
        cli.fail("%s is already on your list, at %s; nothing was added" % (name, lib.shown(held)))
    if held != checkout:
        cli.write_projects(dict({key: path for key, path in projects.items() if path != checkout}, **{name: checkout}))
    has_origin = overview.has_origin(checkout)
    print(json.dumps({"project": overview.facts(name, checkout, has_origin, overview.Answers()),
                      "is_new": held != checkout, "takes_files": has_origin and takes_files(checkout)}))


def takes_files(checkout: str) -> bool:
    """Whether to offer Suede's files: the person can push to the project, and it has none yet."""
    if lib.load_contract(checkout):
        return False
    try:
        repository = overview.ask_github(["repo", "view", "--json", "viewerPermission"], checkout, 10)
    except (overview.Unreachable, overview.NoAccess):
        return False
    return repository["viewerPermission"] in overview.WRITERS


def cmd_remove(args) -> None:
    cli.person_only("remove")
    projects = cli.read_projects()
    if args.project not in projects:
        cli.fail("No project called %s. Try suede list." % args.project)
    working = [worktree for worktree, work in overview.recorded(args.project).items() if work.on_it]
    if working:
        cli.fail("Claude is working on %s in %s, so it stays on your list." % (", ".join(sorted(working)), args.project))
    folder = lib.shown(projects.pop(args.project))
    cli.write_projects(projects)
    print("\u2713 %s is off your list. Its files are still in %s.\n`suede add %s` puts it back."
          % (args.project, folder, folder))


def cmd_project_setting(args) -> None:
    cli.person_only("config")
    checkout = listed(args.project)
    if args.setting == "versioning":
        if args.value not in versions.SCHEMES:
            cli.fail("versions work by %s, not %s" % (" or ".join(versions.SCHEMES), args.value))
        project_settings.change(args.project, checkout, versioning=args.value)
        return
    if args.value not in project_settings.WAYS:
        cli.fail("a project is published by %s, not %s" % (", ".join(project_settings.WAYS), args.value))
    if (args.value == project_settings.COMMAND) != bool(args.command_line):
        cli.fail("`command`, and only that, needs the command to run")
    publish = {"how": args.value}
    if args.command_line:
        publish["command"] = args.command_line
    project_settings.change(args.project, checkout, publish=publish)


def register(add) -> None:
    adding = add("add", cmd_add, "put a project on the person's list; `suede add` of the npm package asks for it")
    adding.add_argument("folder")

    removing = add("remove", cmd_remove, "take a project off the person's list; its files stay")
    removing.add_argument("project")

    setting = add("project-setting", cmd_project_setting, "keep how a project is published or versioned; `suede config` "
                                                          "asks for it")
    setting.add_argument("project")
    setting.add_argument("setting", choices=["publish", "versioning"])
    setting.add_argument("value", help="command, tag or manually; or chronver or semver")
    setting.add_argument("command_line", nargs="?", metavar="command", help="what `suede publish` runs")
