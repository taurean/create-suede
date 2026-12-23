"""`suede list` and `suede issue`: every project on this Mac, with what git, Suede's records and its host say about
the work in it. The menus of the npm package's `suede` get their data from `suede list --json`."""
import concurrent.futures
import json
import os
import tempfile
import time
from typing import Dict, List, NamedTuple, Optional, Tuple

from . import answers, cli, gate, host, identity, lib, project_settings, releases, session_review_setting, \
    versions, worktrees

HOST_SECONDS = 3
AT_ONCE = 32
NO_REMOTE = "no GitHub or Tangled remote"
ISSUES_ASKED = 1000
ON_IT, STOPPED, READY, FAILING, IN_PROGRESS, MERGED = (
    "Claude is on it", "Claude stopped", "ready to merge", "checks failing", "in progress", "merged")


def issues_asked(checkout: str, seconds: float) -> List[host.Issue]:
    return host.open_issues(checkout, ISSUES_ASKED, seconds)


QUESTIONS = {"issues": issues_asked, "open_prs": host.own_open_pull_requests, "merged_prs": host.merged_pull_requests}


class Answers(NamedTuple):
    """What the host said about one project. A field is None when it was not asked or did not answer."""
    issues: Optional[List[host.Issue]] = None
    open_prs: Optional[List[host.PullRequest]] = None
    merged_prs: Optional[List[host.PullRequest]] = None
    problem: Optional[str] = None


def asked(checkouts: Dict[str, str], deadline: float) -> Tuple[Dict[str, Answers], Optional[str]]:
    """What the host says about each project, and why it could not be asked, if it could not."""
    trouble = None
    found = {name: {} for name in checkouts}
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        waiting = {(name, field): pool.submit(
            lambda ask, checkout: ask(checkout, max(0.1, deadline - time.monotonic())), ask, checkout)
            for name, checkout in checkouts.items() for field, ask in QUESTIONS.items()}
        for (name, field), future in waiting.items():
            try:
                found[name][field] = future.result()
            except host.Unasked as failure:
                trouble = trouble or str(failure)
            except host.NotOnHost:
                found[name]["problem"] = NO_REMOTE
            except host.Unreadable as failure:
                found[name]["problem"] = str(failure)
            except host.Failure as failure:
                found[name]["problem"] = "%s says: %s" % (host.name(checkouts[name]), failure)
    return {name: Answers(**fields) for name, fields in found.items()}, trouble


class Work(NamedTuple):
    """What Suede's records say about one task."""
    built_here: bool = False  # a Claude worker was started to build it
    on_it: bool = False  # a session of any role is at work on it
    building: bool = False  # a session is at work in the task's own worktree
    stopped: bool = False  # its builder ended or waits for an answer
    issue: Optional[host.Id] = None


def recorded(project: str) -> Dict[str, Work]:
    """The work on each of the project's tasks, by the name of its worktree."""
    found = {}
    for record in cli.load_tasks().values():
        if record.get("project") != project:
            continue
        name, status = record["task"], cli.shown_status(record)
        before, building = found.get(name, Work()), record.get("role") == "build"
        running = status == "running"
        found[name] = Work(before.built_here or building, before.on_it or running,
                           running if building else before.building,
                           status in ("draft", "ended", "idle, no PR") if building else before.stopped,
                           record.get("issue") or before.issue)
    return found


def is_reviewed(checkout: str, pr: host.PullRequest) -> bool:
    """Whether the gate's review, and for an R0 pull request its hands-on test, passed on the head commit. A merge of
    the base into the branch keeps a pass, so commits that are on the base do not count. `suede merge` decides."""
    markers = [gate.VERDICT_MARKER]
    if gate.declared_tier(pr.body) == gate.SENSITIVE or gate.raised_in(pr.comments):
        markers.append(gate.TEST_RESULT_MARKER)
    return all(passes_on_head(checkout, pr, gate.results(marker, pr.comments)) for marker in markers)


def passes_on_head(checkout: str, pr: host.PullRequest, results: List[Tuple[str, str]]) -> bool:
    if not results or results[-1][0] != "pass":
        return False
    if results[-1][1] == pr.head:
        return True
    code, since = lib.git(["rev-list", "--no-merges", pr.head, "^" + results[-1][1], "^origin/" + pr.base], checkout)
    return code == 0 and not since


def state_of(checkout: str, work: Work, pr: Optional[host.PullRequest], merged: Optional[bool]) -> str:
    if work.on_it:
        return ON_IT
    if merged:
        return MERGED
    results = pr.checks if pr else []
    if work.stopped and (not pr or pr.draft):
        return STOPPED
    if host.FAILED in results:
        return FAILING
    ready = pr and not pr.draft and results and all(result == host.PASSED for result in results)
    return READY if ready and (not work.built_here or is_reviewed(checkout, pr)) else IN_PROGRESS


def tasks_of(name: str, checkout: str, base: str, base_ref: str, said: Answers) -> List[dict]:
    """The project's tasks: each worktree, then each open pull request and running worker that has none here."""
    works, started_for = recorded(name), worktrees.issues(checkout)
    open_prs = {pr.branch: pr for pr in said.open_prs or []}
    known = worktrees.bases(checkout, base, base_ref, said.merged_prs)
    tasks = []

    def add(task: str, branch: Optional[str], folder: Optional[str], merged: Optional[bool]) -> None:
        work, pr = works.get(task, Work()), open_prs.pop(branch, None)
        issue = started_for.get(branch) or work.issue
        tasks.append({"name": task, "label": worktrees.label(task), "branch": branch, "folder": folder,
                      "issue": issue, "issue_shown": issue and host.shown(issue),
                      "state": state_of(checkout, work, pr, merged),
                      "merged": merged, "worker_running": work.building, "made_by_claude": work.built_here,
                      "pr": pr and {"number": pr.id, "id": pr.id, "shown": pr.shown, "title": pr.title, "url": pr.url}})

    for worktree in worktrees.listed(checkout):
        if not worktrees.is_companion(worktree.name):
            merged = False if worktree.branch in open_prs else worktrees.is_merged(checkout, worktree, known)
            add(worktree.name, worktree.branch, worktree.path, merged)
    for branch in list(open_prs):
        add(cli.pr_task(branch), branch, None, False)
    here = {task["name"] for task in tasks}
    for task, work in works.items():
        if work.on_it and task not in here:
            add(task, "worktree-" + task, None, False)
    return tasks


def has_origin(checkout: str) -> bool:
    return os.path.isdir(checkout) and bool(lib.origins(checkout))


def facts(name: str, checkout: str, has_remote: bool, said: Answers) -> dict:
    """What `suede list --json` says about one project. `on_github` is from before there was a second host: it says that
    the project is on one. Only the host's answer tells an `origin` that is on neither."""
    project = {"name": name, "checkout": checkout, "problem": None, "tasks": []}
    if not os.path.isdir(checkout):
        return dict(project, problem="its folder is gone: %s. If it moved, run `suede add` in its new place"
                                     % lib.shown(checkout))
    if lib.repo_root(checkout) is None:
        return dict(project, problem="%s is not a git repository" % lib.shown(checkout))
    contract = lib.load_contract(checkout)
    base, base_ref = lib.protected_branches(contract)[0], lib.base_ref(checkout, contract)
    manifest = versions.manifest(lib.read_if_there(os.path.join(checkout, "package.json")))
    last = versions.newest(lib.git(["tag", "--list"], checkout)[1].splitlines())
    # A release leaves the version in package.json on the base branch as it was.
    version = last or manifest.version
    waiting = releases.waiting(name, checkout, base_ref) if has_remote else None
    return dict(project, base=base, has_origin=has_remote,
                on_github=has_remote and said.problem != NO_REMOTE, host=host.name(checkout), version=version,
                versioning=versions.scheme(version, project_settings.versioning(name, checkout) or manifest.versioning),
                unpublished=waiting and waiting._asdict(), problem=said.problem if has_remote else NO_REMOTE,
                issues=said.issues and [{"number": issue.id, "id": issue.id, "shown": issue.shown, "title": issue.title}
                                        for issue in said.issues],
                tasks=tasks_of(name, checkout, base, base_ref, said))


def standing_in(projects: Dict[str, str]) -> Optional[Tuple[str, str]]:
    """The project whose folder this is, with its main checkout, whether or not it is on the list."""
    here = lib.main_checkout(os.getcwd())
    if not here or os.path.realpath(here) == os.path.realpath(lib.AT_HOME):
        return None
    registered = {os.path.realpath(path): name for name, path in projects.items()}
    return registered.get(os.path.realpath(here)) or lib.project_name(here), here


def overview(only: Optional[str], ask_until: Optional[float]) -> dict:
    """Asks the host until that time, or not at all."""
    listed = cli.read_projects()
    here = standing_in(listed)
    projects = dict(listed, **({here[0]: here[1]} if here and here[0] not in listed else {}))
    if only is not None:
        if only not in projects:
            cli.fail("No project called %s. Try suede list." % only)
        projects = {only: projects[only]}
    reachable = {name: checkout for name, checkout in projects.items() if has_origin(checkout)}
    said, trouble = asked(reachable, ask_until) if ask_until and reachable else ({}, None)
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        found = list(pool.map(lambda item: facts(*item, item[0] in reachable, said.get(item[0], Answers())),
                              sorted(projects.items())))
    root, chosen, suede = lib.repo_root(os.getcwd()), answers.read(), identity.recorded()
    return {"projects": [dict(project, listed=project["name"] in listed) for project in found],
            "here": here and {"project": here[0], "task": None if os.path.realpath(root) == os.path.realpath(here[1])
                              else os.path.basename(root)},
            "suede_on_tangled": suede and {"handle": suede.handle, "did": suede.did},
            "home": lib.AT_HOME, "github": trouble, "terminal": chosen.get("terminal"),
            "backup": bool(chosen.get("backup")), "signs_commits": bool(chosen.get("sign_commits")),
            "session_review": session_review_setting.on_since() is not None}


def in_progress(project: dict) -> List[dict]:
    return [task for task in project["tasks"] if task["state"] != MERGED]


def line_of(project: dict, width: int) -> str:
    if "version" not in project:
        return "%-*s  %s" % (width, project["name"], project["problem"])
    version = project["version"] or "never released"
    if project["version"] and project["versioning"]:
        version += " (%s)" % project["versioning"]
    counts = [project["problem"]] if project["problem"] else []
    if project["issues"] is not None:
        counts.append(cli.counted_noun(len(project["issues"]), "open issue"))
    counts.append("%d in progress" % len(in_progress(project)))
    return "%-*s  %s  %s" % (width, project["name"], version, ", ".join(counts))


def cmd_list(args) -> None:
    ask_until = None if args.local else time.monotonic() + HOST_SECONDS
    if args.local_first:
        print(json.dumps(overview(args.project, None)), flush=True)
    found = overview(args.project, ask_until)
    if args.json:
        print(json.dumps(found))
        return
    shown = [project for project in found["projects"] if project["listed"] or args.project]
    if not shown:
        print("No projects yet. `suede new` makes one, and `suede add` lists one you already have.")
    width = max((len(project["name"]) for project in shown), default=0)
    for project in shown:
        print(line_of(project, width))
    if found["github"]:
        print("\n%s, so this is what this Mac knows." % found["github"])


# Filing an issue


def cmd_issue(args) -> None:
    if lib.in_claude_session():
        cli.refuse_in_worker("issue")
        if args.visible_to_others:
            cli.person_only("issue --visible-to-others")
    projects = cli.read_projects()
    here = standing_in(projects)
    if here:
        projects.setdefault(*here)
    if args.project not in projects:
        cli.fail("No project called %s. Try suede list." % args.project)
    title = args.title.strip()
    if not title:
        cli.fail("the issue needs a title; nothing was filed")
    root = projects[args.project]
    if not os.path.isdir(root):
        cli.fail("%s's folder is gone: %s; nothing was filed" % (args.project, root))
    with cli.explained("issue not filed"):
        issue = next((issue for issue in host.open_issues(root) if issue.title == title), None)
        filed = issue is None
        if filed:
            if not args.visible_to_others and not host.can_push(root):
                cli.needs_a_yes("%s belongs to someone else, so the issue will be visible to others there."
                                % args.project, "--visible-to-others")
            with tempfile.NamedTemporaryFile("w", suffix=".md") as body:
                issue = host.create_issue(root, title, body.name)
    if args.json:
        print(json.dumps({"number": issue.id, "id": issue.id, "shown": issue.shown, "url": issue.url,
                          "filed": filed}))
    elif filed:
        print("\u2713 Filed %s issue %s: %s\n%s" % (args.project, issue.shown, title, issue.url))
    else:
        print("%s issue %s already has that title, so nothing was filed.\n%s" % (args.project, issue.shown, issue.url))


def register(add) -> None:
    listing = add("list", cmd_list, "print each project's version, open issues and work in progress", "ls")
    listing.add_argument("--json", action="store_true", help="also each task's branch, folder, issue and state")
    listing.add_argument("--project", help="only this project")
    listing.add_argument("--local", action="store_true", help="only what this Mac knows, without asking any host")
    listing.add_argument("--local-first", action="store_true",
                         help="with --json: a line with what this Mac knows, and then one with the hosts' answers")

    issue = add("issue", cmd_issue, "file an issue with only a title, unless an open one has that title")
    issue.add_argument("project")
    issue.add_argument("title")
    issue.add_argument("--json", action="store_true", help="print its number and link as JSON")
    issue.add_argument("--visible-to-others", action="store_true",
                       help="file it in a repository of someone else; the person's to say")
