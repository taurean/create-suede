"""The end of a task: `suede test`, `suede prune`, `suede close`, and what follows a merge.

Every command here takes complete arguments and never asks. The npm package's `suede` shows the plan that `--json`
prints, asks, and runs the command again with `--agreed` and the digest of what it showed.
"""
import json
import os
import subprocess
from typing import List, Optional, Tuple

from . import checks, cli, host, lib, overview, removal, verify, versions, worktrees

COMPLETED, NOT_PLANNED = "completed", "not planned"
REASONS = (COMPLETED, NOT_PLANNED)
CLOSED = "closed"  # a worker's task that `suede status` lists no more
COMMITS_SHOWN = 10
MANAGERS = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"), ("bun.lockb", "bun"))


def project_checkout(name: Optional[str]) -> Tuple[str, str]:
    """The project called `name`, or without one the project of this folder, with its main checkout."""
    projects = cli.read_projects()
    here = overview.standing_in(projects)
    if here:
        projects.setdefault(*here)
    if name is None:
        return here or cli.fail("name a project: %s" % ", ".join(sorted(projects)))
    if name not in projects:
        cli.fail("No project called %s. Try suede list." % name)
    if not os.path.isdir(projects[name]):
        cli.fail("%s's folder is gone: %s" % (name, projects[name]))
    return name, projects[name]


# Tests


def cmd_test(args) -> None:
    root = cli.repo_here()
    contract = lib.load_contract(root) or {}
    if not args.all and verify.command(contract, "test_scoped"):
        failure = cli.scoped_tests_failure(root)
        if failure:
            cli.fail(failure)
        print("\u2713 Quick tests passed\nsuede test --all runs the slow ones too.")
        return
    command = verify.command(contract, "test_all") or package_tests(root)
    if not command:
        cli.fail("%s has no tests that Suede can run: suede.json names none, and package.json has no `test` script"
                 % lib.project_name(root))
    print("suede: `%s`" % command, flush=True)
    code = subprocess.run(command, cwd=root, shell=True).returncode
    if code != 0:
        cli.fail("tests fail: `%s` ended with code %d" % (command, code))
    print("\u2713 All tests passed")


def package_tests(root: str) -> Optional[str]:
    if not versions.manifest(lib.read_if_there(os.path.join(root, "package.json"))).test:
        return None
    used = [name for lockfile, name in MANAGERS if os.path.exists(os.path.join(root, lockfile))]
    return "%s test" % (used + ["npm"])[0]


# Removing worktrees


def cmd_prune(args) -> None:
    if args.agreed:
        cli.person_only("prune --agreed")
    _name, checkout = project_checkout(args.project)
    if args.agreed:
        prune_agreed(checkout, dict(pair.rsplit("=", 1) for pair in args.agreed))
        return
    found = removal.candidates(checkout)
    if args.json:
        print(json.dumps({"worktrees": [removal.as_data(each) for each in found]}))
        return
    if not args.yes and not args.dry_run:
        cli.fail("prune asks which worktrees to remove only in `suede prune` of the npm package. Here it takes "
                 "--dry-run or --yes")
    going = [each for each in found if each.merged and not removal.losses(each) and not removal.reason_to_keep(each)]
    staying = [line for line in (why_it_stays(each) for each in found if each not in going) if line]
    if not going:
        print("\n".join(["Nothing to prune."] + staying))
    elif args.dry_run:
        print("\n".join(["Would remove:"] + ["  " + each.label for each in going] + staying))
    else:
        report([removal.remove(checkout, each) for each in going], staying)


def why_it_stays(candidate: removal.Candidate) -> Optional[str]:
    """Nothing for work that is not merged, of which there may be a lot."""
    if candidate.merged is None:
        return "Kept %s: it may be merged, but %s could not be asked." % (
            candidate.label, host.name(candidate.worktree.path))
    if not candidate.merged:
        return None
    return "Kept %s: %s." % (candidate.label, removal.reason_to_keep(candidate)
                             or "it is merged, but holds " + removal.losses(candidate))


def prune_agreed(checkout: str, digests: dict) -> None:
    done = []
    for candidate in removal.candidates(checkout, list(digests)):
        if candidate.digest != digests[candidate.worktree.name]:
            done.append(removal.Removed(False, ["Kept %s: something in it changed since you were asked. "
                                                "Run `suede prune` again." % candidate.label]))
        else:
            done.append(removal.remove(checkout, candidate))
    report(done, [])


def report(done: List[removal.Removed], staying: List[str]) -> None:
    count = sum(each.removed for each in done)
    print("\n".join(["\u2713 Removed %s" % cli.counted_noun(count, "worktree") if count else "Nothing removed."]
                    + [line for each in done for line in each.lines] + staying))


# Closing an issue


class Closing:
    """An open issue, with its pull requests and its worktrees."""

    def __init__(self, project: str, checkout: str, ident: host.Id):
        self.shown, self.checkout = host.shown(ident), checkout
        with cli.explained("issue %s not closed" % self.shown):
            ident = host.resolved(checkout, ident)
            try:
                issue = host.issue(checkout, ident)
            except host.IsPullRequest:
                issue = None
            if not issue or issue.state != host.OPEN:
                cli.fail("%s has no open issue %s." % (project, self.shown))
            opened = host.own_open_pull_requests(checkout)
        started = [branch for branch, each in worktrees.issues(checkout).items() if each == ident]
        records = [record["task"] for record in cli.load_tasks().values()
                   if record.get("project") == lib.project_name(checkout) and record.get("issue") == ident]
        names = [each.name for each in worktrees.listed(checkout) if each.branch in started or each.name in records]
        branches = started + ["worktree-" + task for task in records]
        self.id, self.title = ident, issue.title
        self.prs = [pr for pr in opened if pr.branch in branches or host.closes(checkout, pr.body, ident)]
        self.worktrees = removal.candidates(checkout, names) if names else []

    @property
    def digest(self) -> str:
        return "-".join([str(self.id)] + [str(pr.id) for pr in self.prs] + [each.digest for each in self.worktrees])

    def close(self, reason: str) -> None:
        for pr in self.prs:
            with cli.explained("issue %s not closed" % self.shown):
                host.close_pull_request(self.checkout, pr.id)
            print("\u2713 Closed pull request %s" % pr.shown)
        close_issue(self.checkout, self.id, reason)
        print("\u2713 Closed %s as %s" % (self.shown, reason))
        if not self.worktrees:
            print("It had no worktree, so there was nothing else to remove.")
        for candidate in self.worktrees:
            done = removal.remove(self.checkout, candidate)
            removed = ["\u2713 Removed the %s worktree" % candidate.label] if done.removed else []
            print("\n".join(removed + done.lines))


def close_issue(checkout: str, ident: host.Id, reason: str) -> None:
    with cli.explained("issue %s not closed" % host.shown(ident)):
        host.close_issue(checkout, ident, reason)


def cmd_close(args) -> None:
    task = cli.load_tasks().get(args.project) if args.issue is None else None
    if task:
        if args.json:
            print(json.dumps({"task": args.project, "project": task["project"], "status": task["status"],
                              "becomes": CLOSED}))
        else:
            cli.update_task(args.project, status=CLOSED)
        return
    cli.person_only("close")
    if args.issue is None:
        cli.fail("No project, issue or worker's task is called %s. Try suede list." % args.project)
    if args.reason not in REASONS:
        cli.fail('invalid --reason: use completed or "not planned"')
    ident = host.id_in(args.issue)
    if ident is None:
        cli.fail("%s is not the number, key or link of an issue" % args.issue)
    closing = Closing(*(project_checkout(args.project) + (ident,)))
    for candidate in closing.worktrees:
        if candidate.in_use:
            cli.fail("Nothing closed. %s stays, because %s." % (candidate.label, candidate.in_use))
    if args.json:
        print(json.dumps({"id": closing.id, "shown": closing.shown, "title": closing.title,
                          "prs": [{"id": pr.id, "shown": pr.shown} for pr in closing.prs], "digest": closing.digest,
                          "worktrees": [removal.as_data(each) for each in closing.worktrees]}))
        return
    refuse_to_close(closing, args)
    closing.close(args.reason)


def refuse_to_close(closing: Closing, args) -> None:
    """Before anything changed, so that an issue is not closed while its worktree has to stay."""
    if args.agreed:
        if args.agreed != closing.digest:
            cli.fail("Nothing closed: something changed since you were asked. Run `suede close` again.")
    elif not args.yes:
        cli.fail("Nothing closed. --yes says yes to closing it and removing its worktree")
    for candidate in closing.worktrees if args.yes else []:
        if candidate.files:
            cli.fail("Nothing closed. The %s worktree has files that are nowhere else, which --yes does not cover: %s"
                     % (candidate.label, ", ".join(candidate.files)))


# A pull request without flags


def branch_issue(root: str, branch: str) -> Optional[host.Id]:
    return worktrees.issues(root).get(branch)


def default_title(root: str, base: str, issue: Optional[host.Id]) -> str:
    """The issue's title, or the first commit's for work that has no issue."""
    if issue:
        return cli.read_issue(issue, root).title
    return subjects(root, base)[0]


def subjects(root: str, base: str) -> List[str]:
    """The subject of each commit of the branch, oldest first."""
    return cli.must(["git", "log", "--reverse", "--no-merges", "--format=%s", base + "..HEAD"], cwd=root).splitlines()


def default_body(root: str, base: str, draft: bool) -> str:
    """A description in the form that CI requires. Without a draft, the tests it names have to pass before the push."""
    all_of_them = subjects(root, base)
    shown = ["- " + subject for subject in all_of_them[:COMMITS_SHOWN]]
    if len(all_of_them) > COMMITS_SHOWN:
        shown.append("- and %s" % cli.counted_noun(len(all_of_them) - COMMITS_SHOWN, "more commit"))
    tests = verify.scoped_command(root, lib.load_contract(root))
    if draft:
        verified = "Not tested yet: this is a draft."
    elif tests:
        verified = "The project's quick tests passed before the push. CI runs the rest."
    else:
        verified = "The project names no quick tests. CI runs what it has."
    return "## What\n\n%s\n\n## Ask\n\nNone\n\n## Verified\n\n%s\n" % ("\n".join(shown), verified)


# After a merge


def after_merge(root: str, pr: host.PullRequest) -> None:
    """Closes the issue if the merge did not, and removes the worktree if it holds nothing else."""
    checkout, branch = lib.main_checkout(root), pr.branch
    task = cli.pr_task(branch)
    print("\u2713 Merged %s" % worktrees.label(task))
    records = cli.build_records(lib.project_name(checkout), task)
    issue = branch_issue(checkout, branch) or next((each["issue"] for _, each in records if each.get("issue")), None)
    if issue:
        if cli.read_issue(issue, checkout).state == host.OPEN:
            close_issue(checkout, issue, COMPLETED)
        print("\u2713 Closed issue %s" % host.shown(issue))
    name = next((each.name for each in worktrees.listed(checkout) if each.branch == branch), None)
    for candidate in removal.candidates(checkout, [name], pr) if name else []:
        why = why_it_stays(candidate._replace(merged=True)) if removal.losses(candidate) else None
        done = removal.Removed(False, [why]) if why else removal.remove(checkout, candidate)
        print("\n".join((["\u2713 Removed the worktree"] if done.removed else []) + done.lines))


def register(add) -> None:
    test = add("test", cmd_test, "run the project's quick tests, or without any all of its tests")
    test.add_argument("--all", action="store_true", help="run every test")

    prune = add("prune", cmd_prune, "remove the worktrees whose work has merged")
    prune.add_argument("project", nargs="?")
    how = prune.add_mutually_exclusive_group()
    how.add_argument("--dry-run", action="store_true", help="print what would go, and change nothing")
    how.add_argument("--yes", action="store_true", help="remove each merged one that holds nothing else")
    how.add_argument("--json", action="store_true", help="print every task worktree and what would be lost with it")
    how.add_argument("--agreed", action="append", metavar="NAME=DIGEST",
                     help="remove this one, whose losses the person was shown and agreed to; for the npm package")

    close = add("close", cmd_close, "close an issue with its pull request and worktree, for the person only; or with "
                                    "the id of a worker's task, mark that task closed")
    close.add_argument("project", metavar="project or task id", nargs="?")
    close.add_argument("issue", nargs="?")
    close.add_argument("--reason", default=COMPLETED, help='completed or "not planned"')
    how = close.add_mutually_exclusive_group()
    how.add_argument("--yes", action="store_true",
                     help="also when commits go that are not on origin; never when files do")
    how.add_argument("--json", action="store_true", help="print what would go, and change nothing")
    how.add_argument("--agreed", metavar="DIGEST", help="of what the person was shown; for the npm package")
