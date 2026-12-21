"""`suede list` and `suede issue`: every project on this Mac, with what git, Suede's records and GitHub say about the
work in it. The menus of the npm package's `suede` get their data from `suede list --json`."""
import concurrent.futures
import json
import os
import re
import subprocess
import tempfile
import time
from typing import Dict, List, NamedTuple, Optional, Tuple

from . import answers, cli, gate, lib, project_settings, versions, worktrees

GITHUB_SECONDS = 3
AT_ONCE = 32
UNREACHABLE = re.compile(r"error connecting to|could not resolve host|dial tcp|no such host|network is unreachable|"
                         r"timeout|connection refused", re.IGNORECASE)
NO_REMOTE = "no GitHub remote"
NO_GITHUB_REMOTE = re.compile(r"no git remotes found|known GitHub host", re.IGNORECASE)
SIGNED_OUT = re.compile(r"gh auth login")
WRITERS = ("ADMIN", "MAINTAIN", "WRITE")
OPEN_PR_FIELDS = "number,title,url,body,isDraft,headRefName,headRefOid,baseRefName,statusCheckRollup,comments"
MERGED_PR_FIELDS = "number,headRefName,headRefOid,baseRefName"
QUESTIONS = {
    "issues": ["issue", "list", "--state", "open", "--limit", "1000", "--json", "number,title"],
    "open_prs": ["pr", "list", "--state", "open", "--author", "@me", "--limit", "100", "--json", OPEN_PR_FIELDS],
    "merged_prs": ["pr", "list", "--state", "merged", "--limit", "200", "--json", MERGED_PR_FIELDS],
}
ON_IT, STOPPED, READY, FAILING, IN_PROGRESS, MERGED = (
    "Claude is on it", "Claude stopped", "ready to merge", "checks failing", "in progress", "merged")
GREEN = ("SUCCESS", "NEUTRAL", "SKIPPED")
UNFINISHED = ("", "PENDING", "EXPECTED")


class Unreachable(Exception):
    """GitHub cannot be asked at all, which is no project's fault."""


class NoAccess(Exception):
    """GitHub answers, but not about this project."""


def ask_github(args: List[str], checkout: str, seconds: float) -> object:
    try:
        proc = subprocess.run(["gh"] + args, cwd=checkout, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=seconds)
    except subprocess.TimeoutExpired:
        raise Unreachable("GitHub could not be reached")
    except FileNotFoundError:
        raise Unreachable("GitHub was not asked: `gh` is not installed. Install it with `brew install gh`")
    if proc.returncode == 0:
        return json.loads(proc.stdout)
    if NO_GITHUB_REMOTE.search(proc.stderr):
        raise NoAccess(NO_REMOTE)
    if SIGNED_OUT.search(proc.stderr):
        raise Unreachable("GitHub was not asked: `gh` is not signed in. Run `gh auth login`")
    if UNREACHABLE.search(proc.stderr):
        raise Unreachable("GitHub could not be reached")
    raise NoAccess("GitHub says: " + (proc.stderr.strip().splitlines() or ["nothing"])[0])


class Answers(NamedTuple):
    """What GitHub said about one project. A field is None when it was not asked or did not answer."""
    issues: Optional[List[dict]] = None
    open_prs: Optional[List[dict]] = None
    merged_prs: Optional[List[dict]] = None
    problem: Optional[str] = None


def asked(checkouts: Dict[str, str], deadline: float) -> Tuple[Dict[str, Answers], Optional[str]]:
    """What GitHub says about each project, and why it could not be asked, if it could not."""
    trouble = None
    found = {name: {} for name in checkouts}
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        waiting = {(name, field): pool.submit(
            lambda args, checkout: ask_github(args, checkout, max(0.1, deadline - time.monotonic())), args, checkout)
            for name, checkout in checkouts.items() for field, args in QUESTIONS.items()}
        for (name, field), future in waiting.items():
            try:
                found[name][field] = future.result()
            except Unreachable as error:
                trouble = trouble or str(error)
            except NoAccess as error:
                found[name]["problem"] = str(error)
    return {name: Answers(**fields) for name, fields in found.items()}, trouble


class Work(NamedTuple):
    """What Suede's records say about one task."""
    built_here: bool = False  # a Claude worker was started to build it
    on_it: bool = False  # a session of any role is at work on it
    building: bool = False  # a session is at work in the task's own worktree
    stopped: bool = False  # its builder ended or waits for an answer
    issue: Optional[int] = None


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


def check_results(pr: dict) -> List[str]:
    """How each CI check of an open pull request stands, without the two that are the gate's own."""
    return [(check.get("conclusion") or check.get("state") or "").upper() for check in pr["statusCheckRollup"] or []
            if check.get("context") != cli.GATE_CONTEXT and check.get("workflowName") != cli.GATE_WORKFLOW]


def is_reviewed(checkout: str, pr: dict) -> bool:
    """Whether the gate's review, and for an R0 pull request its hands-on test, passed on the head commit. A merge of
    the base into the branch keeps a pass, so commits that are on the base do not count. `suede merge` decides."""
    comments = cli.comment_bodies(pr)
    markers = [gate.VERDICT_MARKER]
    if gate.declared_tier(pr["body"]) == gate.SENSITIVE or gate.raised_in(comments):
        markers.append(gate.TEST_RESULT_MARKER)
    return all(passes_on_head(checkout, pr, gate.results(marker, comments)) for marker in markers)


def passes_on_head(checkout: str, pr: dict, results: List[Tuple[str, str]]) -> bool:
    if not results or results[-1][0] != "pass":
        return False
    if results[-1][1] == pr["headRefOid"]:
        return True
    code, since = lib.git(["rev-list", "--no-merges", pr["headRefOid"], "^" + results[-1][1],
                           "^origin/" + pr["baseRefName"]], checkout)
    return code == 0 and not since


def state_of(checkout: str, work: Work, pr: Optional[dict], merged: Optional[bool]) -> str:
    if work.on_it:
        return ON_IT
    if merged:
        return MERGED
    results = check_results(pr) if pr else []
    if work.stopped and (not pr or pr["isDraft"]):
        return STOPPED
    if any(result not in GREEN + UNFINISHED for result in results):
        return FAILING
    ready = pr and not pr["isDraft"] and results and all(result in GREEN for result in results)
    return READY if ready and (not work.built_here or is_reviewed(checkout, pr)) else IN_PROGRESS


def tasks_of(name: str, checkout: str, base: str, base_ref: str, github: Answers) -> List[dict]:
    """The project's tasks: each worktree, then each open pull request and running worker that has none here."""
    works, started_for = recorded(name), worktrees.issues(checkout)
    open_prs = {pr["headRefName"]: pr for pr in github.open_prs or []}
    known = worktrees.bases(checkout, base, base_ref, github.merged_prs)
    tasks = []

    def add(task: str, branch: Optional[str], folder: Optional[str], merged: Optional[bool]) -> None:
        work, pr = works.get(task, Work()), open_prs.pop(branch, None)
        tasks.append({"name": task, "label": worktrees.label(task), "branch": branch, "folder": folder,
                      "issue": started_for.get(branch) or work.issue, "state": state_of(checkout, work, pr, merged),
                      "merged": merged, "worker_running": work.building, "made_by_claude": work.built_here,
                      "pr": pr and {key: pr[key] for key in ("number", "title", "url")}})

    for worktree in worktrees.listed(checkout):
        if not worktrees.is_companion(worktree.name):
            merged = False if worktree.branch in open_prs else worktrees.is_merged(checkout, worktree, known)
            add(worktree.name, worktree.branch, worktree.path, merged)
    for branch in list(open_prs):
        add(cli.pr_task({"headRefName": branch}), branch, None, False)
    here = {task["name"] for task in tasks}
    for task, work in works.items():
        if work.on_it and task not in here:
            add(task, "worktree-" + task, None, False)
    return tasks


def unreleased(checkout: str, base_ref: str, last: Optional[str]) -> int:
    code, output = lib.git(["rev-list", "--count", "--first-parent", base_ref] + (["^" + last] if last else []), checkout)
    return int(output) if code == 0 else 0


def has_origin(checkout: str) -> bool:
    return os.path.isdir(checkout) and lib.git(["remote", "get-url", "origin"], checkout)[0] == 0


def facts(name: str, checkout: str, has_remote: bool, github: Answers) -> dict:
    """What `suede list --json` says about one project. Only GitHub's answer tells an `origin` on another host."""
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
    version = manifest.version or last
    settings = project_settings.of(name, checkout)
    return dict(project, base=base, has_origin=has_remote,
                on_github=has_remote and github.problem != NO_REMOTE, version=version,
                versioning=versions.scheme(version, settings.get("versioning") or manifest.versioning),
                last_release=last, unreleased=unreleased(checkout, base_ref, last),
                on_tag=(settings.get("publish") or {}).get("how") == project_settings.ON_TAG,
                problem=github.problem if has_remote else NO_REMOTE,
                issues=github.issues, tasks=tasks_of(name, checkout, base, base_ref, github))


def standing_in(projects: Dict[str, str]) -> Optional[Tuple[str, str]]:
    """The project whose folder this is, with its main checkout, whether or not it is on the list."""
    here = lib.main_checkout(os.getcwd())
    if not here or os.path.realpath(here) == os.path.realpath(lib.AT_HOME):
        return None
    registered = {os.path.realpath(path): name for name, path in projects.items()}
    return registered.get(os.path.realpath(here)) or lib.project_name(here), here


def overview(only: Optional[str], ask_until: Optional[float]) -> dict:
    """Asks GitHub until that time, or not at all."""
    listed = cli.read_projects()
    here = standing_in(listed)
    projects = dict(listed, **({here[0]: here[1]} if here and here[0] not in listed else {}))
    if only is not None:
        if only not in projects:
            cli.fail("No project called %s. Try suede list." % only)
        projects = {only: projects[only]}
    reachable = {name: checkout for name, checkout in projects.items() if has_origin(checkout)}
    github, trouble = asked(reachable, ask_until) if ask_until and reachable else ({}, None)
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        found = list(pool.map(lambda item: facts(*item, item[0] in reachable, github.get(item[0], Answers())),
                              sorted(projects.items())))
    root, chosen = lib.repo_root(os.getcwd()), answers.read()
    return {"projects": [dict(project, listed=project["name"] in listed) for project in found],
            "here": here and {"project": here[0], "task": None if os.path.realpath(root) == os.path.realpath(here[1])
                              else os.path.basename(root)},
            "home": lib.AT_HOME, "github": trouble, "terminal": chosen.get("terminal"),
            "backup": bool(chosen.get("backup")), "signs_commits": bool(chosen.get("sign_commits"))}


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
    ask_until = None if args.local else time.monotonic() + GITHUB_SECONDS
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


def existing_issue(root: str, title: str) -> Optional[dict]:
    open_issues = cli.gh_read(["issue", "list", "--state", "open", "--limit", cli.EVERY_ISSUE, "--json",
                               "number,title,url"], root, "issue not filed")
    return next((issue for issue in open_issues if issue["title"] == title), None)


def can_push(root: str, subject: str) -> bool:
    return cli.gh_read(["repo", "view", "--json", "viewerPermission"], root, subject)["viewerPermission"] in WRITERS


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
    issue = existing_issue(root, title)
    filed = issue is None
    if filed:
        if not args.visible_to_others and not can_push(root, "issue not filed"):
            cli.needs_a_yes("%s belongs to someone else, so the issue will be visible to others there."
                            % args.project, "--visible-to-others")
        with tempfile.NamedTemporaryFile("w", suffix=".md") as body:
            url = cli.gh_output(["issue", "create", "--title", title, "--body-file", body.name], root,
                                "issue not filed").strip()
        issue = {"number": int(url.rsplit("/", 1)[-1]), "url": url}
    if args.json:
        print(json.dumps({"number": issue["number"], "url": issue["url"], "filed": filed}))
    elif filed:
        print("\u2713 Filed %s issue #%d: %s\n%s" % (args.project, issue["number"], title, issue["url"]))
    else:
        print("%s issue #%d already has that title, so nothing was filed.\n%s"
              % (args.project, issue["number"], issue["url"]))


def register(add) -> None:
    listing = add("list", cmd_list, "print each project's version, open issues and work in progress", "ls")
    listing.add_argument("--json", action="store_true", help="also each task's branch, folder, issue and state")
    listing.add_argument("--project", help="only this project")
    listing.add_argument("--local", action="store_true", help="only what this Mac knows, without asking GitHub")
    listing.add_argument("--local-first", action="store_true",
                         help="with --json: a line with what this Mac knows, and then one with GitHub's answer")

    issue = add("issue", cmd_issue, "file an issue with only a title, unless an open one has that title")
    issue.add_argument("project")
    issue.add_argument("title")
    issue.add_argument("--json", action="store_true", help="print its number and link as JSON")
    issue.add_argument("--visible-to-others", action="store_true",
                       help="file it in a repository of someone else; the person's to say")
