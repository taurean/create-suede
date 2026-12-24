"""suede: the one command for work that leaves the sandbox or touches the project's host."""
import argparse
import contextlib
import datetime
import hashlib
import json
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, NamedTuple, NoReturn, Optional, Set, TextIO, Tuple

from . import agents, attestation, audit, backup, checks, clock, finish, gate, git_access, home, host, host_choice, \
    identity, installation, ledger, lib, local_changes, lsp, moving, night, notes, on_tangled, overview, projects, release, \
    releases, rogue, session, session_review, sim, summaries, tangled, tangled_login, terminal, turn, verify
from .installation import fail, read_text

MODELS = {"build": {gate.ROUTINE: "sonnet", gate.STANDARD: "opus", gate.SENSITIVE: "opus"},
          "review": {gate.ROUTINE: "sonnet", gate.STANDARD: "opus", gate.SENSITIVE: "fable"},
          "test": {gate.SENSITIVE: "sonnet"}}
NIGHT_MODEL = "fable"
KEEPER_TICK = 30
HIGH_EFFORT = {("build", gate.SENSITIVE), ("test", gate.SENSITIVE)}
SEED_MINUTES = {"S": 10, "M": 30, "L": 90}
MAX_WORKERS = 8
STATUS_EXCERPT_CHARS = 100
DRIFT_REVIEW_EVERY = 10
GOAL_WARNING_MINUTES = 30
CI_ASKED_SECONDS = 20
MERGE_ASKED_SECONDS = 30
CI_STARTS_MINUTES = 5
FINISHED = ("merged", "closed", "reviewed", "tested", "continued")
PROJECTS_FILE = "projects.json"
OFFICIAL_MARKETPLACE = os.path.join(lib.HOME, ".claude", "plugins", "marketplaces", lsp.OFFICIAL, ".claude-plugin",
                                    "marketplace.json")
HOSTNAME = re.compile(r"(\*\.)?([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]*[a-z0-9])?", re.IGNORECASE)
DIGITS_AND_DOTS = re.compile(r"(\*\.)?[0-9.]+")
NUMBERED_LINE = re.compile(r"\s*\d+[.)]\s")
NOTES_HEADING = re.compile(r"\s*Notes:\s*$")
NOTHING_DRIVEN = re.compile(r"nothing (?:was |got )?driven|drove nothing|no scenarios? (?:was|were) driven|"
                            r"\b(?:all|every)(?: \w+)? scenarios? (?:is|are) (?:marked )?not hands-on", re.IGNORECASE)
NOTE_LINE = re.compile(r"\s*- ")
PROMPTS = {
    "build": "You are the builder for task `%(task)s` (tier %(tier)s) in %(project)s. "
             "Follow your agent instructions. The brief:\n\n%(brief)s",
    "review": "You are the fresh-session reviewer for task `%(task)s` (tier %(tier)s) in %(project)s. "
              "You have no context from the builder, by design. Follow your agent instructions. The brief:\n\n%(brief)s",
    "final": "You are the fresh-session reviewer for the final review of task `%(task)s` (tier %(tier)s) in %(project)s, "
             "which was built in increments. You have no context from the builder, by design. Follow your agent "
             "instructions, with one difference: read the PR with `suede show --task %(task)s --final`, which prints "
             "the whole diff and the earlier verdicts. Judge the whole diff against the goal's done-means below. Do "
             "not reopen a point an earlier verdict passed unless the whole diff breaks it. The brief:\n\n%(brief)s",
    "test": "You are the hands-on tester for task `%(task)s` (tier %(tier)s) in %(project)s, PR %(pr)s. You have not "
            "seen the code, by design. Follow your agent instructions. The brief:\n\n%(brief)s",
}
START_SECONDS = 120
BACKGROUNDED = re.compile(r"^backgrounded · (\S+) ·", re.MULTILINE)
REX_TIMEOUT = "3s"
REX_RUN_SECONDS = 10
GATE_WAITING = "Merge with `suede merge`; a merge from this page skips Suede's gate"
GATE_PASSED = "Suede's gate passed for this commit"
GATE_WAIVED = "Merged by a person, without a review"
CLOSES_LINE = ("This task is %s issue %s. End `## What` in the PR description with the line `%s`, so that the merge "
               "closes the issue.")
FIX_ROUND_LINE = ("Your PR failed its latest review or hands-on test. Fix what the verdict below found, commit, and "
                  "run `suede pr` to update the PR. The verdict, word for word:")
RED_CI_LINE = ("CI failed on %s, your PR's head commit. Fix what failed, commit, and run `suede pr` to update the PR. The "
               "end of each failed check's log:")

SOURCE_ROOT = lib.SOURCE_ROOT


def must(cmd: List[str], cwd: Optional[str] = None, env: Optional[Dict[str, str]] = None) -> str:
    code, output, errors = lib.read(cmd, cwd=cwd, env=env)
    if code != 0:
        fail("`%s` failed:\n%s" % (" ".join(cmd[:4]), lib.tail(output + errors)))
    return output.strip()


def with_origin(args: List[str], cwd: str, otherwise: str = "") -> str:
    """Runs a git command that talks to origin. When it fails, the command stops, and says what did not happen."""
    try:
        return git_access.run(args, cwd)
    except git_access.Failure as failure:
        fail(otherwise + str(failure))


@contextlib.contextmanager
def explained(what: str):
    """Stops the command when the host fails in here. `what` is what cannot be read, or did not happen."""
    try:
        yield
    except host.Failure as failure:
        fail("%s: %s" % (what, failure))


def task_pr(repo: str, task: str) -> Optional[host.PullRequest]:
    """The newest pull request of a task's branch, or None when it has none."""
    with explained("cannot read the PR of worktree-%s" % task):
        return host.pull_request_from(repo, "worktree-" + task)


def find_pr(root: str, ident: host.Id) -> Optional[host.PullRequest]:
    with explained("cannot read PR %s" % host.shown(ident)):
        return host.pull_request(root, host.resolved(root, ident))


def resolved(root: str, ident: Optional[host.Id], otherwise: str) -> Optional[host.Id]:
    """The id as the project's host gives it, which is what Suede records and compares. `otherwise` is what did not
    happen when there is no such id."""
    with explained(otherwise):
        return host.resolved(root, ident) if ident is not None else None


def projects_file() -> str:
    """projects.json in the orchestrator's folder: the per-machine map from project name to main checkout."""
    if os.environ.get("SUEDE_PROJECTS"):
        return os.environ["SUEDE_PROJECTS"]
    return os.path.join(home_checkout(), PROJECTS_FILE)


def home_checkout() -> str:
    """The orchestrator's folder: the checkout that this code runs from, or for the locked copy `~/Developer/@home`."""
    if SOURCE_ROOT != installation.LOCK_ROOT:
        return SOURCE_ROOT
    if not home.exists():
        fail("%s is missing. Ask the person to run `suede setup`, which makes it." % lib.AT_HOME)
    return lib.AT_HOME


def names_project(repo: str, name: str) -> bool:
    return os.path.isdir(repo) and lib.main_checkout(repo) is not None and lib.project_name(repo) == name


def seeded_projects() -> dict:
    """Each project's repo from its most recently started task, for a machine that had tasks before the registry."""
    latest = {}
    for task in sorted(load_tasks().values(), key=lambda value: value.get("started", 0)):
        latest[task["project"]] = task["repo"]
    return {name: repo for name, repo in latest.items() if names_project(repo, name)}


def read_projects() -> dict:
    path = projects_file()
    if not os.path.exists(path):
        projects = seeded_projects()
        write_projects(projects)
        return projects
    try:
        return json.loads(read_text(path))
    except ValueError as exc:
        fail("%s is not valid JSON (%s); fix it by hand or delete it to rebuild it from task state" % (path, exc))


def write_projects(projects: dict) -> None:
    path = projects_file()
    handle, staged = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".projects-", suffix=".json")
    with os.fdopen(handle, "w") as staging:
        json.dump(projects, staging, indent=2, sort_keys=True)
        staging.write("\n")
    os.replace(staged, path)


def register_project(repo: str) -> None:
    """Record `repo`, a main checkout, under its project name; a path keeps one name."""
    name = lib.project_name(repo)
    projects = read_projects()
    held = projects.get(name)
    if held and held != repo and names_project(held, name):
        print("project registry keeps %s at %s; %s also names itself %s and was not registered"
              % (name, held, repo, name))
        return
    projects = {key: path for key, path in projects.items() if path != repo}
    projects[name] = repo
    write_projects(projects)


def project_repo(name: str) -> str:
    projects = read_projects()
    if not projects:
        fail("no projects are registered in %s yet; pass --repo <path> to the first dispatch" % projects_file())
    if name not in projects:
        fail("unknown project %s; known: %s" % (name, ", ".join(sorted(projects))))
    repo = projects[name]
    if not os.path.isdir(repo):
        fail("project %s is registered at %s, which no longer exists; pass --repo <new path> to the next dispatch"
             % (name, repo))
    return repo


def named_repo(args) -> Optional[str]:
    """The path given by --repo, or the one --project names."""
    if getattr(args, "project", None):
        return project_repo(args.project)
    return getattr(args, "repo", None)


def repo_here(args=None) -> str:
    path = os.path.expanduser(named_repo(args) or os.getcwd())
    root = lib.repo_root(os.path.realpath(path))
    if not root:
        fail("%s is not inside a git repository" % path)
    return root


def refuse_in_worker(command: str) -> None:
    if lib.in_task_worktree(os.getcwd()):
        fail("`suede %s` is the orchestrator's: run it from the repository's main checkout, not from the task "
             "worktree %s" % (command, os.getcwd()))


def person_only(command: str) -> None:
    """Every command of the locked copy leaves Claude's sandbox without a prompt, so each one that Claude may not run
    says so itself."""
    if lib.in_claude_session():
        fail("`suede %s` is for the person only. Nothing was changed. Ask them to run it in their own terminal."
             % command)


# On this exit code the npm package's `suede` asks what the last line says, and on a yes gives the flag.
NEEDS_A_YES = 3


def needs_a_yes(why: str, flag: str) -> NoReturn:
    if lib.in_claude_session():
        fail("%s Nothing was changed. Ask the person: only they can say yes." % why)
    print("suede: nothing was changed. `%s` says yes to this:\n%s" % (flag, why), file=sys.stderr)
    sys.exit(NEEDS_A_YES)


def claude_session() -> Optional[str]:
    """The id of the Claude Code session whose Bash command this is; a subagent's command has its parent's."""
    return os.environ.get("CLAUDE_CODE_SESSION_ID")


def night_here() -> Optional[dict]:
    """The night this session runs, or None when it is no night session. One whose night is not the current one, such
    as a session that was replaced, may not act for it."""
    if not night.is_night_session(claude_session()):
        return None
    return night.current(claude_session()) or fail(
        "this is a night session, but no longer the current one, so it can neither dispatch nor merge")


def refuse_at_night(args) -> None:
    command = args.command
    if command == "night":
        command += " " + args.action
    elif command == "drift" and args.checked:
        command += " --checked"
    if command in night.REFUSED_COMMANDS:
        fail("the night session cannot run `suede %s`: %s" % (command, night.REFUSED_COMMANDS[command]))


def load_tasks() -> dict:
    return lib.read_state("tasks")


def update_task(task_id: Optional[str], **fields) -> None:
    with lib.changed_state("tasks") as tasks:
        if task_id in tasks:
            tasks[task_id].update(fields)


MIN_SAMPLE_MINUTES = 2


def estimate_minutes(project: str, tier: str, size: str) -> dict:
    """The median build time of the narrowest pool with at least 3 samples.

    A sample is a first build that opened its PR. Fix rounds and continued increments run on a PR that is
    already open. A run under MIN_SAMPLE_MINUTES built nothing of its own, such as a scratch test task.
    """
    samples = []
    for value in load_tasks().values():
        if value.get("role") != "build" or value.get("fix_round") or value.get("increment"):
            continue
        if not (value.get("pr_opened") and value.get("started")):
            continue
        minutes = (value["pr_opened"] - value["started"]) / 60.0
        if minutes >= MIN_SAMPLE_MINUTES:
            samples.append((value.get("project"), gate.current_tier(value.get("tier")), value.get("size"), minutes))
    pools = [("%s %s/%s" % (project, tier, size), [m for p, t, s, m in samples if (p, t, s) == (project, tier, size)]),
             ("%s/%s" % (tier, size), [m for _p, t, s, m in samples if (t, s) == (tier, size)]),
             (size, [m for _p, _t, s, m in samples if s == size])]
    for name, pool in pools:
        if len(pool) >= 3:
            return {"minutes": max(1, round(statistics.median(pool))),
                    "basis": "median of %d %s tasks" % (len(pool), name)}
    return {"minutes": SEED_MINUTES[size], "basis": "uncalibrated starting guess"}


def cmd_estimate(args) -> None:
    result = estimate_minutes(lib.project_name(named_repo(args)), args.tier, args.size)
    print("about %d minutes (%s)" % (result["minutes"], result["basis"]))


def cmd_dispatch(args) -> None:
    refuse_in_worker("dispatch")
    tonight = night_here()
    repo = main_checkout_of(named_repo(args))
    refuse_worker_without_access(repo, args.cloud)
    try:
        git_access.check(repo)
    except git_access.Failure as failure:
        fail("no session started: %s" % failure)
    args.issue, args.fixes = (resolved(repo, ident, "no session started") for ident in (args.issue, args.fixes))
    audit.run(repo)
    if tonight:
        refuse_night_dispatch(repo, args, tonight)
    register_project(repo)
    if args.role == "build":
        refuse_slug_of_another_role(args.task)
    if args.fix_round and (args.cloud or args.role != "build"):
        fail("--fix-round resumes a local builder session; it cannot be combined with %s"
             % ("--cloud" if args.cloud else "--role " + args.role))
    hosts = worker_hosts(repo)
    running = [value for value in load_tasks().values() if value.get("status") == "running"]
    if len(running) >= MAX_WORKERS and not args.force:
        fail("%d workers already running (%s); the cap is %d. Wait, or `suede close <task-id>` a dead one."
             % (len(running), ", ".join(v["task"] for v in running), MAX_WORKERS))
    project = lib.project_name(repo)
    fix = what_to_fix(repo, args.task) if args.fix_round else None
    worktree_path = os.path.join(repo, lib.WORKTREES_DIR, args.task)
    session, not_resumable = builder_session(project, args.task, worktree_path) if fix else (None, None)
    increment = continued_increment(repo, project, args) if args.role == "build" else None
    if args.role == "review":
        refuse_useless_review(repo, args.task, args.final)
    estimate = estimate_minutes(project, args.tier, args.size)
    task_id = "%s-%s-%d" % (project, args.task, int(time.time()))
    values = {"task": args.task, "tier": args.tier, "project": project, "brief": read_text(args.brief)}
    if args.role == "test":
        values["pr"] = pr_ready_for_test(repo, args).shown
    prompt = PROMPTS["final" if args.final else args.role] % values
    if args.role == "build" and args.issue:
        prompt += "\n\n" + CLOSES_LINE % (host.name(repo), host.shown(args.issue), host.closing_line(args.issue))
    if fix:
        prompt += "\n\n" + fix
    model = MODELS[args.role][args.tier]
    if args.role in ("build", "review") and not args.cloud:
        for line in lsp.dispatch_warnings(lib.git(["ls-files", "-z"], repo)[1].split("\0"), OFFICIAL_MARKETPLACE,
                                          installation.INSTALLED_PLUGINS, installation.USER_SETTINGS):
            print(line)
    if args.cloud:
        command = ["claude", "--cloud", prompt]
        if hosts:
            print("allowed_hosts: %s\nThese take effect only when they are also in the cloud environment's "
                  "allowed domains at claude.ai/code." % ", ".join(hosts))
    else:
        worktree = lib.WORKTREE_PREFIXES[args.role] + args.task
        flags = ["--model", model, "--permission-mode", "auto", "--agent", "suede:" + args.role + "er"]
        if (args.role, args.tier) in HIGH_EFFORT:
            flags += ["--effort", "high"]
        settings = {"env": dict({lib.WORKER_MARKER: "1"}, **worker_authorship(repo))}
        if hosts:
            settings["sandbox"] = {"network": {"allowedDomains": hosts}}
        flags += ["--settings", json.dumps(settings)]
        command = ["claude", "--bg", "--worktree", worktree, "-n", "%s · %s" % (project, worktree)] + flags + [prompt]
    if args.role == "build" and not args.cloud:
        trouble = agents.end(builder_sessions(project, args.task), repo)
        if trouble:
            fail("no session started: an earlier builder of %s could work beside it. %s" % (args.task, trouble))
    if args.role == "build" and not increment and not args.cloud and not os.path.isdir(worktree_path):
        start_worktree_from_origin(repo, "worktree-" + args.task, worktree_path)
    record = {"project": project, "repo": repo, "task": args.task, "tier": args.tier, "size": args.size,
              "role": args.role, "where": "cloud" if args.cloud else "local", "model": model,
              "estimate_min": estimate["minutes"], "started": int(time.time()), "status": "running"}
    if increment:
        record["increment"] = increment
    if args.final:
        record["final"] = True
    if args.fixes:
        record.update(fixes=args.fixes, fixes_shown=host.shown(args.fixes))
    if args.fix_round:
        record["fix_round"] = True
    if args.issue:
        record.update(issue=args.issue, issue_shown=host.shown(args.issue))
    if tonight:
        record["night"] = tonight["id"]
        os.environ.pop(lib.NIGHT_MARKER, None)  # or the worker's service process would hand it to other sessions
        if needs_scorecard(args):
            record["scorecard"] = night.scorecard_lines(read_text(args.scorecard))
    earlier = [key for key, value in build_records(project, args.task) if value.get("status") not in FINISHED]
    with lib.changed_state("tasks") as tasks:
        tasks[task_id] = record
    resumed = False
    if session:
        code, output = lib.run(["claude", "--bg", "--resume", session] + flags + [fix], cwd=worktree_path,
                              timeout=START_SECONDS)
        resumed = code == 0
        if not resumed:
            not_resumable = (session, (output.strip().splitlines() or ["`claude` exited %d" % code])[0])
    if not_resumable:
        print("could not resume %s: %s; starting a cold session" % not_resumable)
    if not resumed:
        code, output = lib.run(command, cwd=repo, timeout=START_SECONDS)
        recording = args.role in attestation.RECORDING_ROLES and not args.cloud
        if code != 0 and not (recording and code == lib.TIMED_OUT):
            update_task(task_id, status="closed")
            fail("could not start the worker:\n%s" % lib.tail(output))
        if recording:
            if code == lib.TIMED_OUT:
                started, why = None, "`claude --bg` timed out after %d seconds" % START_SECONDS
            else:
                started, why = started_session(output, repo)
            if started:
                record = learn_session(task_id, started)
                if record.get("bound") == "claimed":
                    print("%s is bound to session %s, which `suede dispatch` did not start (it started %s); the "
                          "binding stays claimed" % (worktree, record["session"], started))
            else:
                print("no expected session for %s: %s; the first session to start there claims the task"
                      % (worktree, why))
    if increment:
        for key in earlier:
            update_task(key, status="continued")
    lib.log_event("task_dispatched", task_id=task_id, orchestrator=claude_session(), **record)
    print("%s\ntask-id: %s\nestimate: about %d minutes (%s)"
          % (lib.tail(output), task_id, estimate["minutes"], estimate["basis"]))


def refuse_worker_without_access(repo: str, cloud: bool) -> None:
    """Before anything of the task exists."""
    if cloud and host.name(repo) == host.TANGLED:
        fail("no session started: --cloud is for GitHub projects. A cloud session gets its repository from GitHub, and "
             "Suede's key and login for Tangled are only on this Mac. Dispatch it without --cloud")
    with explained("no session started"):
        trouble = host.worker_trouble(repo)
    if trouble:
        fail("no session started: " + trouble)


def worker_authorship(repo: str) -> Dict[str, str]:
    """On Tangled a worker's commits are Suede's."""
    with explained("no session started"):
        return identity.authorship() if host.name(repo) == host.TANGLED else {}


def worker_hosts(repo: str) -> List[str]:
    """The hosts that a worker reaches besides those of the machine's settings, which have GitHub's."""
    hosts = committed_allowed_hosts(repo)
    with explained("no session started"):
        return list(dict.fromkeys(hosts + tangled.worker_hosts(repo))) if host.name(repo) == host.TANGLED else hosts


def needs_scorecard(args) -> bool:
    return args.role == "build" and not args.fix_round


def refuse_night_dispatch(repo: str, args, tonight: dict) -> None:
    """Refuses, with every reason, a dispatch that the night's rules do not allow. The project's suede.json is read as
    origin has it, so an edit in the checkout opts nothing in."""
    project, events, tasks = lib.project_name(repo), ledger.read_events(), load_tasks().values()
    running = sum(1 for task in tasks if task.get("night") == tonight["id"] and task["status"] == "running")
    blockers = night.dispatch_blockers(tonight, args, project, events, running, int(time.time()))
    if not blockers and needs_scorecard(args):
        blockers = night_build_blockers(repo, project, args, tonight, events)
    if blockers:
        fail("no session started: the night does not allow this dispatch:\n  - " + "\n  - ".join(blockers))


def night_build_blockers(repo: str, project: str, args, tonight: dict, events: List[dict]) -> List[str]:
    """What the scorecard, the project, the issue and the slug hold against a new night build."""
    issue = read_issue(args.issue, repo, whole=True)
    blockers = night.scorecard_blockers(read_text(args.scorecard)) if args.scorecard else [
        "a night build needs `--scorecard <file>`"]
    blockers += night_project_blockers(repo, project, events)[args.tier]
    blockers += night.issue_blockers(issue, tonight, project, events)
    tonights = [pick.task for pick in night.picks(events, tonight["id"]) if pick.project == project]
    if args.task not in tonights and slug_is_taken(repo, project, args.task):
        blockers.append("task `%s` names work from before this pick; pick a new slug" % args.task)
    return blockers


def night_project_blockers(repo: str, project: str, events: List[dict]) -> Dict[str, List[str]]:
    """What the project, as origin has it now, holds against a night build at each tier that a night may build."""
    base = lib.protected_branches(lib.load_contract(repo))[0]
    fetched(repo, base)
    contract, today = contract_on_origin(repo, base), datetime.date.today()
    suspended = standard_hold(repo, contract, project, base, events) if night.switched_on(contract, today) else None
    red = red_runs_on(repo, base, "no session started")
    return {tier: night.project_blockers(contract, tier, suspended, red, base, today)
            for tier in (gate.ROUTINE, gate.STANDARD)}


def slug_is_taken(repo: str, project: str, task: str) -> bool:
    """Whether a build of `task` would go on from earlier work, which then would count as the night's own."""
    return bool(build_records(project, task)) or os.path.isdir(os.path.join(repo, lib.WORKTREES_DIR, task)) \
        or task_pr(repo, task) is not None


def contract_on_origin(root: str, base: str) -> dict:
    """suede.json as origin's `base` has it, which must be fetched; empty when there is none."""
    code, text = lib.git(["show", "origin/%s:%s" % (base, lib.CONTRACT_FILE)], root)
    if code != 0:
        return {}
    try:
        return json.loads(text)
    except ValueError as error:
        fail("%s on origin/%s is not valid JSON in %s: %s" % (lib.CONTRACT_FILE, base, root, error))


def started_session(output: str, repo: str) -> Tuple[Optional[str], str]:
    """The full id of the session `claude --bg` says it started, or None and why it cannot be learned.

    `claude --bg` prints only the id's first eight characters; `claude agents --json` maps them to the full id."""
    short = BACKGROUNDED.search(output)
    if not short:
        return None, "`claude --bg` printed no `backgrounded · <id> ·` line"
    listed, trouble = agents.listed(repo)
    if listed is None:
        return None, trouble
    found = [agent["sessionId"] for agent in listed if agent.get("id") == short.group(1)
             and str(agent.get("sessionId", "")).startswith(short.group(1))]
    if len(found) != 1:
        return None, "`claude agents --json` lists no session %s" % short.group(1)
    return found[0], ""


def learn_session(task_id: str, started: str) -> dict:
    """Records `started` as the task's expected session. A session that the SessionStart hook already bound becomes
    "expected" when it is that one; any other binding stays as it is."""
    with lib.changed_state("tasks") as tasks:
        record = tasks[task_id]
        record["expected_session"] = started
        if record.get("session") == started:
            record["bound"] = "expected"
        return dict(record)


def main_checkout_of(path: str) -> str:
    repo = lib.main_checkout(os.path.realpath(os.path.expanduser(path)))
    if not repo:
        fail("%s is not a git repository" % path)
    return repo


def refuse_slug_of_another_role(task: str) -> None:
    for role, prefix in lib.WORKTREE_PREFIXES.items():
        if prefix and task.startswith(prefix):
            fail("--task %s starts with `%s`, so its worktree would be read as a %s session and `suede pr` "
                 "would not record its PR; pick a slug that does not start with %s"
                 % (task, prefix, role, " or ".join("`%s`" % p for p in lib.WORKTREE_PREFIXES.values() if p)))


def committed_allowed_hosts(repo: str) -> List[str]:
    """The outside hosts the project's pages load, as committed in the main checkout.

    Not the worktree or the working copy, so a builder cannot grant its own sessions a host.
    """
    code, text = lib.git(["show", "HEAD:" + lib.CONTRACT_FILE], repo)
    hosts = json.loads(text).get("allowed_hosts", []) if code == 0 else []
    if not isinstance(hosts, list):
        fail("allowed_hosts in %s's suede.json must be a list of hostnames, not %s" % (repo, json.dumps(hosts)))
    for host in hosts:
        if not isinstance(host, str) or not HOSTNAME.fullmatch(host) or DIGITS_AND_DOTS.fullmatch(host):
            fail("allowed_hosts entry %s in %s's suede.json is not a hostname or *.hostname, such as "
                 "fonts.gstatic.com or *.example.com; no session started" % (json.dumps(host), repo))
    return hosts


def build_records(project: str, task: str) -> List[Tuple[str, dict]]:
    return [(key, value) for key, value in load_tasks().items()
            if value.get("project") == project and value.get("task") == task and value.get("role") == "build"]


def what_to_fix(repo: str, task: str) -> str:
    """What the builder is told to fix on the task's open PR: the newest review or hands-on test, when that is a fail,
    and each check that failed on the head commit. A verdict on an older commit was answered by the commits since, so
    red CI on those takes its place."""
    pr = task_pr(repo, task)
    if not pr or pr.state != host.OPEN:
        fail("worktree-%s has no open PR; --fix-round answers a failed verdict or red CI on one" % task)
    markers = (gate.VERDICT_MARKER, gate.TEST_RESULT_MARKER)
    records = (latest_record(marker, [body]) for body in reversed(pr.comments) for marker in markers)
    verdict = next((record for record in records if record), None)
    checks_run = ci_checks(repo, pr)
    logs = failed_logs(repo, checks_run)
    parts = []
    if verdict and verdict[0] == "fail" and (verdict[1] == pr.head or not logs):
        parts += [FIX_ROUND_LINE, verdict[2]]
    if logs:
        parts += [RED_CI_LINE % pr.head[:8]] + logs
    if not parts:
        fail("no session started: --fix-round answers a failed verdict or red CI. On %s %s, and CI: %s" % (
            pr.url, "the latest verdict is %s on %s" % (verdict[0], verdict[1][:8]) if verdict
            else "no verdict is recorded", ci_summary([check.bucket for check in checks_run]) if checks_run
            else "no checks reported"))
    return "\n\n".join(parts)


def builder_sessions(project: str, task: str) -> Set[str]:
    """Every session that was started or resumed to build the task."""
    builds = {key for key, _ in build_records(project, task)}
    return {session for session, task_id in clock.worker_sessions(ledger.read_events()) if task_id in builds}


def end_builders(project: str, task: str, repo: str) -> None:
    """After a merge, which stands whether or not they end."""
    trouble = agents.end(builder_sessions(project, task), repo)
    if trouble:
        note("the session that built %s goes on: %s" % (task, trouble))


def builder_session(project: str, task: str, worktree: str) -> Tuple[Optional[str], Optional[Tuple[str, str]]]:
    """The session id of the task's latest build, or None and (what, why) it cannot be resumed."""
    builds = {key for key, _value in build_records(project, task)}
    sessions = [event["session"] for event in ledger.read_events()
                if event.get("event") == "session_start" and event.get("task_id") in builds and event.get("session")]
    if not sessions:
        return None, (task, "no builder session is recorded")
    if not os.path.isdir(worktree):
        return None, (sessions[-1], "its worktree %s is gone" % worktree)
    return sessions[-1], None


def continued_increment(repo: str, project: str, args) -> Optional[int]:
    """The increment number when the task already has an open PR, or None for a first build.

    A continued build runs in the same worktree and branch, so its commits land on the same PR.
    """
    earlier = build_records(project, args.task)
    running = [key for key, value in earlier if value.get("status") == "running"]
    if running:
        fail("%s's previous build %s is still running; wait for it, or `suede close` it if it is dead"
             % (args.task, running[-1]))
    branch = "worktree-" + args.task
    worktree = os.path.join(repo, lib.WORKTREES_DIR, args.task)
    pr = task_pr(repo, args.task)
    if pr and pr.state == host.MERGED and os.path.isdir(worktree):
        fail("%s from `%s` is already merged and its worktree is still on that branch; pick a new slug"
             % (pr.url, branch))
    if not pr or pr.state != host.OPEN:
        return None
    if args.cloud:
        fail("%s already has an open PR (%s); its next increment runs locally, so dispatch it without --cloud"
             % (args.task, pr.url))
    restore_worktree(repo, branch, worktree)
    return max([value.get("increment", 1) for _key, value in earlier] or [1]) + 1


def restore_worktree(repo: str, branch: str, worktree: str) -> None:
    """Recreate a task's worktree from its pushed branch when it is gone."""
    if not os.path.isdir(worktree):
        with_origin(["fetch", "origin", branch], repo)
        must(["git", "worktree", "add", "--no-track", worktree, "-B", branch, "origin/" + branch], cwd=repo)


def start_worktree_from_origin(repo: str, branch: str, worktree: str) -> None:
    """Create a new task's worktree at the base branch as it is on origin, not as the local checkout last pulled it."""
    base = lib.protected_branches(lib.load_contract(repo))[0]
    with_origin(["fetch", "origin", base], repo, "no session started: ")
    must(["git", "worktree", "add", "--no-track", worktree, "-b", branch, "origin/" + base], cwd=repo)


def cmd_update_branch(args) -> None:
    """Merge the base branch into a task's branch in its worktree and push, so its PR is no longer behind.

    A local merge, not GitHub's: the worktree stays level with origin for the next increment, and the merge
    is git's own, which is what a pass needs to carry over it.
    """
    repo = main_checkout_of(named_repo(args))
    running = [key for key, value in build_records(lib.project_name(repo), args.task)
               if value.get("status") == "running"]
    if running:
        fail("%s's build %s is still running; update the branch after it opens its PR or ends"
             % (args.task, running[-1]))
    branch = "worktree-" + args.task
    pr = task_pr(repo, args.task)
    if not pr or pr.state != host.OPEN:
        fail("%s has no open PR to update" % branch)
    base = "origin/" + pr.base
    worktree = os.path.join(repo, lib.WORKTREES_DIR, args.task)
    restore_worktree(repo, branch, worktree)
    if lib.current_branch(worktree) != branch:
        fail("%s is not on %s; nothing was merged or pushed" % (worktree, branch))
    changes = must(["git", "status", "--porcelain"], cwd=worktree)
    if changes:
        fail("%s has uncommitted changes; nothing was merged or pushed:\n%s" % (worktree, changes))
    with_origin(["fetch", "origin", branch, pr.base], worktree)
    local, remote = (must(["git", "rev-parse", ref], cwd=worktree) for ref in ("HEAD", "origin/" + branch))
    if local != remote:
        fail("%s in %s is at %s, which differs from origin's %s; nothing was merged or pushed. Dispatch the builder "
             "to push or reconcile it." % (branch, worktree, local[:8], remote[:8]))
    if is_ancestor(worktree, base, "HEAD"):
        print("%s already has %s; nothing to merge" % (branch, base))
        return
    code, output = lib.run(["git", "merge", "--no-edit", base], cwd=worktree, timeout=120, env=commit_environment(repo))
    if code != 0:
        conflicted = must(["git", "diff", "--name-only", "--diff-filter=U"], cwd=worktree)
        if not conflicted:
            fail("`git merge %s` failed in %s:\n%s" % (base, worktree, lib.tail(output)))
        must(["git", "merge", "--abort"], cwd=worktree)
        fail("merging %s into %s conflicts in %s; the merge was aborted and nothing was pushed. To take %s in, "
             "dispatch the builder to resolve it." % (base, branch, ", ".join(conflicted.split()), pr.base))
    with_origin(["push", "origin", branch], worktree)
    head = must(["git", "rev-parse", "HEAD"], cwd=worktree)
    with explained("pushed %s, but its PR is not up to date" % head[:8]):
        host.update_pull_request(worktree, pr)
        host.mark_gate(worktree, head, False, GATE_WAITING)
    print("merged %s into %s as %s and pushed; CI runs on it next.\n%s" % (base, branch, head[:8], pr.url))


def commit_environment(root: str) -> Dict[str, str]:
    """For a commit of whoever acts."""
    with explained("no commit was made"):
        return identity.commit_environment(host.name(root) == host.TANGLED)


def is_ancestor(root: str, commit: str, descendant: str) -> bool:
    code, output = lib.run(["git", "merge-base", "--is-ancestor", commit, descendant], cwd=root, timeout=30)
    if code not in (0, 1):
        fail("cannot tell whether %s is in %s:\n%s" % (commit, descendant, lib.tail(output)))
    return code == 0


def refuse_useless_review(repo: str, task: str, final: bool) -> None:
    pr = task_pr(repo, task)
    if not pr:
        return
    failed = failed_names(ci_checks(repo, pr))
    if failed:
        fail("no session started: CI failed on %s, the head commit of %s (%s), so its builder goes first: "
             "`suede dispatch --fix-round`" % (pr.head[:8], pr.url, ", ".join(failed)))
    verdict = gate.latest_verdict(pr.comments)
    if verdict and verdict[1] == pr.head and not final:
        result, reviewed = verdict
        fail("nothing was committed on worktree-%s since the %s verdict on %s; a review needs new commits"
             % (task, result, reviewed[:8]))


def pr_ready_for_test(repo: str, args) -> host.PullRequest:
    if args.tier != gate.SENSITIVE:
        fail("a hands-on test is for %s tasks; %s was dispatched as %s" % (gate.SENSITIVE, args.task, args.tier))
    if args.cloud:
        fail("the hands-on test runs in a local tester- worktree; dispatch it without --cloud")
    pr = task_pr(repo, args.task)
    if not pr or pr.state != host.OPEN:
        fail("worktree-%s has no open PR to test" % args.task)
    review, _test = standing_results(repo, pr)
    if not gate.passed(review):
        fail("%s has no passing review for its head commit %s; the tester runs after the review passes"
             % (pr.url, pr.head[:8]))
    return pr


def cmd_work(args) -> None:
    refuse_in_worker("work")
    repo = main_checkout_of(named_repo(args))
    os.chdir(repo)
    os.execvp("claude", ["claude", "--worktree", args.task, "-n", "%s · %s" % (lib.project_name(repo), args.task)])


class RexError(Exception):
    pass


def cmd_rex_label(args) -> None:
    """Starts the goal's clock, and names the orchestrator's own Rex tab after the task and its session after the
    project, each only if unlabelled.

    Labels in the owner's Rex are theirs, so this never renames a labelled item, and never creates, moves or closes
    anything. A label is a convenience, so every failure is one `Rex:` line and the exit code stays 0.
    """
    lib.log_event("goal_started", project=args.project, task=args.task, session=claude_session())
    print("Rex: " + rex_label(args.project, args.task))


def rex_label(project: str, task: str) -> str:
    block = os.environ.get("REX_BLOCK")
    if not block:
        return "not in a Rex terminal; nothing labelled"
    rex = rex_cli()
    if not rex:
        return "no `rex` on PATH or in REX_BIN_DIR; nothing labelled"
    try:
        return label_own_tab_and_session(rex, block, project, task)
    except RexError as error:
        return "%s; nothing labelled" % error
    except (KeyError, IndexError, TypeError, AttributeError):
        return "its JSON is not in the shape suede reads; nothing labelled"


def label_own_tab_and_session(rex: str, block: str, project: str, task: str) -> str:
    view = rex_json(rex, "session", "inspect", block, "--json")
    session_id = view["session_id"]
    window = next((window for window in view["windows"]
                   if any(item["block_id"] == block for layer in window["layers"] for item in layer["blocks"])), None)
    if not window:
        raise RexError("this terminal's tab is not in `rex session inspect`")
    sibling = labelled([other for other in view["windows"] if other is not window], task)
    elsewhere = None if view.get("label") else labelled(
        [listed for listed in rex_json(rex, "ls", "--json")["sessions"] if listed["session_id"] != session_id], project)
    if window.get("label") and not rex_default_tab_label(window):
        tab = "tab `%s` already labelled, left alone" % window["label"]
    elif sibling:
        tab = "tab `%s` already has this task, this tab left unlabelled" % sibling["label"]
    else:
        run_rex(rex, "window", "rename", "-s", session_id, window["window_id"], task)
        tab = "tab named `%s`" % task
    if view.get("label"):
        return "%s; session `%s` already labelled, left alone" % (tab, view["label"])
    if elsewhere:
        return "%s; `%s` is the project's session, this tab stays where it was opened" % (tab, elsewhere["label"])
    try:
        run_rex(rex, "session", "rename", session_id, project)
    except RexError as error:
        return "%s; session not labelled: %s" % (tab, error)
    return "%s; session named `%s`" % (tab, project)


def rex_default_tab_label(window: dict) -> bool:
    """Rex labels a tab nobody named `Window` and eight hex digits of its window ID, such as `Window e0f5e4bc`.

    Rex does not say which eight, so any run of the ID's digits counts.
    """
    default = re.fullmatch(r"Window ([0-9a-f]{8})", window["label"])
    return bool(default) and default.group(1) in window["window_id"].replace("-", "")


def rex_cli() -> Optional[str]:
    """The `rex` on PATH, or the one in `$REX_BIN_DIR`, which Rex puts on PATH only in its own terminals."""
    found = shutil.which("rex")
    if found or not os.environ.get("REX_BIN_DIR"):
        return found
    bundled = os.path.join(os.environ["REX_BIN_DIR"], "rex")
    return bundled if os.access(bundled, os.X_OK) else None


def labelled(items: list, name: str) -> Optional[dict]:
    """The item labelled `name`, else the first whose label matches it ignoring case and all but letters and digits.

    The owner names Rex sessions and tabs by hand, so `Acorn` or `Trail Log` is the session of project
    `acorn` or `trail-log`.
    """
    named = [item for item in items if item.get("label")]
    exact = next((item for item in named if item["label"] == name), None)
    return exact or next((item for item in named if loose_label(item["label"]) == loose_label(name)), None)


def loose_label(label: str) -> str:
    return re.sub(r"[^a-z0-9]", "", label.lower())


def run_rex(rex: str, *args: str) -> str:
    code, output, errors = lib.read([rex, "--autostart=false", "--timeout=" + REX_TIMEOUT] + list(args),
                                    timeout=REX_RUN_SECONDS)
    if code == lib.TIMED_OUT:
        raise RexError("timed out")
    if code != 0 and "connecting to Rex server" in output + errors:
        raise RexError("not running")
    if code != 0:
        first = ((output + errors).strip().splitlines() or ["exit %d" % code])[0]
        raise RexError("`rex %s` failed: %s" % (" ".join(args[:2]), first))
    return output


def rex_json(rex: str, *args: str) -> dict:
    output = run_rex(rex, *args)
    try:
        return json.loads(output)
    except ValueError:
        raise RexError("`rex %s` printed no JSON" % " ".join(args[:2]))


def reconcile_with_host() -> None:
    """Merges and closes done on the host's own page never pass through `suede merge`, so ask the host."""
    states, silent = {host.MERGED: "merged", host.CLOSED: "closed"}, set()
    for key, value in load_tasks().items():
        if value.get("status") == "pr_open" and value.get("pr_url"):
            asked = host.TANGLED if isinstance(value.get("pr_id"), str) else host.GITHUB
            if asked in silent:
                continue
            try:
                state = host.state_of(value["pr_url"], value.get("pr_id"))
            except host.Unasked as failure:
                note("%s, so a PR may have been merged or closed since" % failure)
                silent.add(asked)
                continue
            except host.Failure as failure:
                note("cannot read %s: %s" % (value["pr_url"], failure))
                continue
            if state in states:
                update_task(key, status=states[state])
            if state == host.MERGED:
                end_builders(value["project"], value["task"], value["repo"])


def is_idle(task: dict) -> bool:
    idle = task.get("idle")
    return task.get("status") == "running" and bool(idle) and not session.turned_since(idle["transcript"], idle["at"])


def shown_status(task: dict) -> str:
    if is_idle(task):
        return "idle, no PR" if task.get("role") == "build" else "idle, no verdict"
    return "draft" if task.get("status") == "pr_open" and task.get("draft") else task.get("status")


def last_message(task: dict) -> str:
    message = (task.get("idle") or {}).get("last_message") if is_idle(task) else task.get("last_message")
    return message or "last message unavailable"


def cmd_doctor(args) -> None:
    for line in rogue.lines() + session_review.doctor_lines():
        print("note " + line)
    installation.cmd_doctor(args)


def cmd_login(args) -> None:
    person_only("login")
    tangled_login.log_in_person(args.handle)


def cmd_status(_args) -> None:
    for line in rogue.lines():
        print("note: " + line)
    reconcile_with_host()
    rows = [(key, value) for key, value in load_tasks().items() if value.get("status") not in FINISHED]
    if not rows:
        print("no open tasks")
    for key, value in rows:
        minutes = (int(time.time()) - value.get("started", 0)) // 60
        role = value.get("role")
        if value.get("increment"):
            role += " increment %d" % value["increment"]
        shown = shown_status(value)
        print("%-16s %s · %s  %s %s  %dm (est %sm)  %s  [%s]"
              % (shown, value.get("project"), value.get("task"), gate.current_tier(value.get("tier")), role,
                 minutes, value.get("estimate_min"), value.get("pr_url", ""), key))
        if shown.startswith("idle"):
            print("%-16s last: %s" % ("", " ".join(last_message(value).split())[:STATUS_EXCERPT_CHARS]))
    session_review.print_due()


def late_goal_minutes(task: dict) -> Optional[float]:
    """The minutes on the running goal's clock once they reach GOAL_WARNING_MINUTES, or None: before that, after the
    goal's one warning, when it is ready to merge, and when this session cannot know the clock."""
    events = ledger.read_events()
    goal = ledger.unmerged_goal(events, task["project"], task["task"])
    started_here = any(event["event"] == "goal_started" and event.get("session") == claude_session() for event in goal)
    if not started_here or any(event["event"] == "goal_warned" for event in goal) or clock.ready_at(goal):
        return None
    minutes = clock.goal_clock(goal, clock.Turns(events), now=int(time.time())).minutes
    return minutes if minutes is not None and minutes >= GOAL_WARNING_MINUTES else None


def ci_answer(task: dict) -> Optional[str]:
    """How CI ended on the head of the pull request that the task opened, or None as long as it may still answer."""
    repo, pushed = task["repo"], task.get("pr_head")
    try:
        pr = host.pull_request_from(repo, "worktree-" + task["task"])
        if not pr:
            return None
        # A push can show there a little later, with the checks of the commit before it until then.
        behind = pushed and pr.head != pushed \
            and lib.git(["merge-base", "--is-ancestor", pr.head, pushed], repo)[0] == 0
        checks_run = [] if behind else host.checks(repo, pr)
    except host.Offline:
        return None
    except host.Failure as failure:
        return "CI: cannot be read: %s" % failure
    head = pushed if behind else pr.head
    if not checks_run:
        workflow = os.path.relpath(verify.ci_workflow(repo), repo)
        if lib.git(["cat-file", "-e", "%s:%s" % (pushed or head, workflow)], repo)[0] != 0:
            return "CI: none ran on %s, which has no suede-ci.yml" % head[:8]
        if time.time() < task["pr_opened"] + CI_STARTS_MINUTES * 60:
            return None
        return "CI: none started on %s in %d minutes" % (head[:8], CI_STARTS_MINUTES)
    how = ci_summary([check.bucket for check in checks_run])
    if how == "pending":
        return None
    line = "CI: %s on %s" % (how, head[:8])
    if how == "passing":
        return line
    return "%s: %s\nThe same dispatch with --fix-round sends the builder each failed check's log." % (
        line, ", ".join(failed_names(checks_run)))


def cmd_wait(args) -> None:
    deadline = time.time() + args.timeout * 60
    awaits_ci = False
    while time.time() < deadline:
        task = load_tasks().get(args.task_id) or fail("unknown task %s" % args.task_id)
        shown = shown_status(task)
        awaits_ci = shown == "pr_open"
        answer = ci_answer(task) if awaits_ci else ""
        if shown != "running" and answer is not None:
            print(("%s · %s is %s %s" % (task["project"], task["task"], shown, task.get("pr_url", ""))).rstrip())
            if answer:
                print(answer)
            if shown == "ended" or shown.startswith("idle"):
                print(last_message(task))
            return
        goal_minutes = late_goal_minutes(task)
        if goal_minutes:
            print("%s · %s: the goal is at %d minutes, past %d. The %s has run %d minutes, estimated %s.\n"
                  "Tell the owner what is holding it up and what you recommend, then run the same command again: "
                  "suede wait %s"
                  % (task["project"], task["task"], goal_minutes, GOAL_WARNING_MINUTES, task["role"],
                     (time.time() - task["started"]) // 60, task["estimate_min"], args.task_id))
            lib.log_event("goal_warned", project=task["project"], task=task["task"])
            return
        time.sleep(CI_ASKED_SECONDS if awaits_ci else 10)
    fail(("CI has not answered on the pull request of %s after %d minutes" if awaits_ci
          else "%s is still running after %d minutes") % (args.task_id, args.timeout))


def cmd_wait_merged(args) -> None:
    """Waits for another goal's pull request. Only the host knows of a merge that was made on its own page."""
    root, deadline = repo_here(args), time.time() + args.timeout * 60
    pr, shown = None, host.shown(args.merged)
    while True:
        unreached = None
        try:
            if pr:
                state = host.state_of(pr.url, pr.id)
            else:
                pr = host.pull_request(root, host.resolved(root, args.merged)) \
                    or fail("no PR %s in %s" % (shown, lib.project_name(root)))
                state, shown = pr.state, pr.shown
        except host.Offline as failure:
            state, unreached = None, failure
        except host.Failure as failure:
            fail("cannot read PR %s: %s" % (shown, failure))
        if state == host.MERGED:
            print("%s merged: %s" % (shown, pr.url))
            return
        if state == host.CLOSED:
            print("%s was closed without merging: %s" % (shown, pr.url))
            return
        left = deadline - time.time()
        if left <= 0:
            break
        time.sleep(min(MERGE_ASKED_SECONDS, left))
    if unreached:
        why = "%s, so whether %s merged is not known after %d minutes" % (unreached, shown, args.timeout)
    else:
        why = "%s is still open after %d minutes: %s" % (shown, args.timeout, pr.url)
    where = "--project %s" % args.project if args.project else "--repo %s" % shlex.quote(root)
    fail("%s\nTo go on waiting, run it again: suede wait --merged %s %s --timeout %d"
         % (why, shlex.quote(str(args.merged)), where, args.timeout))


def branch_line(root: str, pr: host.PullRequest) -> List[gate.Step]:
    """The PR branch's own commits on its head's first-parent line, newest first, with what git says about each.

    The commit checked is `pr.head`, the only one that `host.merge` merges.
    """
    base = "origin/" + pr.base
    with_origin(["fetch", "origin", pr.branch, pr.base], root)
    line = []
    for row in must(["git", "rev-list", "--first-parent", "--parents", pr.head, "^" + base],
                    cwd=root).splitlines():
        sha, *parents = row.split()
        merge = len(parents) == 2
        line.append(gate.Step(sha, len(parents), merge and is_ancestor(root, parents[1], base),
                              merge and matches_git_merge(root, sha, parents)))
    return line


def matches_git_merge(root: str, merge: str, parents: List[str]) -> bool:
    """Whether git merges the two parents cleanly into exactly the merge commit's tree.

    The tree, not an empty `--remerge-diff`: a repository's diff settings can hide a change from a diff.
    """
    code, output, errors = lib.read(["git", "merge-tree", "--write-tree"] + parents, cwd=root, timeout=30)
    if code not in (0, 1):
        fail("`git merge-tree` of %s's parents failed:\n%s" % (merge[:8], lib.tail(output + errors)))
    return code == 0 and output.split()[0] == must(["git", "rev-parse", merge + "^{tree}"], cwd=root)


def standing_results(root: str, pr: host.PullRequest) -> Tuple[Optional[gate.Standing], Optional[gate.Standing]]:
    """The review verdict and the hands-on test result that stand for the PR's head commit."""
    return standings(root, pr, [gate.results(marker, pr.comments) for marker in (gate.VERDICT_MARKER,
                                                                                gate.TEST_RESULT_MARKER)])


def standings(root: str, pr: host.PullRequest,
              records: List[List[Tuple[str, str]]]) -> Tuple[Optional[gate.Standing], ...]:
    """For each list of recorded (result, sha) pairs, the latest one when it stands for the PR's head commit.

    Only an open PR's results carry over merges, and only then is its branch walked: `suede merge` deletes a
    merged PR's branch.
    """
    off_head = any(found[-1][1] != pr.head for found in records if found)
    line = branch_line(root, pr) if pr.state == host.OPEN and off_head else []
    return tuple(gate.standing(found, pr.head, line) for found in records)


def carried_note(label: str, standing: gate.Standing, head: str, base: str) -> str:
    return "%s: %s on %s, carried to head %s over %s from %s" % (
        label, standing.result, standing.sha[:8], head[:8], counted_noun(standing.merges, "clean merge"), base)


def review_scope(root: str, pr: host.PullRequest) -> Tuple[str, Optional[List[str]], List[str]]:
    """The scope line, the commits since the latest verdict (None when the whole diff is in scope), and the
    merge commits since it.

    The verdict comments are the record of what was reviewed. Commits that came in by merging the base
    branch were reviewed there, so they are left out; only what each merge commit itself changed is in scope.
    """
    verdict = gate.latest_verdict(pr.comments)
    if not verdict:
        return "Scope: whole diff; no verdict yet.", None, []
    result, reviewed = verdict
    with_origin(["fetch", "origin", pr.branch, pr.base], root)
    if lib.git(["merge-base", "--is-ancestor", reviewed, pr.head], root)[0] != 0:
        return ("Scope: whole diff; %s, which the %s verdict reviewed, is no longer on the branch (rebased or "
                "force-pushed)." % (reviewed[:8], result)), None, []
    since = ["git", "rev-list", "--reverse", pr.head, "^" + reviewed, "^origin/" + pr.base]
    commits = must(since + ["--no-merges"], cwd=root).split()
    merges = must(since + ["--merges"], cwd=root).split()
    counted = [counted_noun(len(commits), "commit")] if commits or not merges else []
    if merges:
        counted.append(counted_noun(len(merges), "merge"))
    return ("Scope: %s%s since the %s verdict on %s; commits merged in from %s are left out."
            % ("" if commits else "only ", " and ".join(counted), result, reviewed[:8], pr.base)), \
        commits, merges


def counted_noun(count: int, noun: str) -> str:
    return "%d %s%s" % (count, noun, "" if count == 1 else "s")


def merge_note(root: str, merge: str) -> str:
    """What a merge commit changed beyond what git would have produced: its conflict resolutions and any
    extra edits, or a line saying it merged cleanly."""
    if must(["git", "show", "--remerge-diff", "--format=", merge], cwd=root).strip():
        return must(["git", "show", "--remerge-diff", merge], cwd=root)
    return "%s: merged cleanly, with no changes of its own." % must(
        ["git", "show", "--no-patch", "--format=%h %s", "--abbrev=8", merge], cwd=root).strip()


def cmd_show(args) -> None:
    root = repo_here(args)
    pr = (find_pr(root, args.pr) if args.pr else task_pr(root, args.task)) \
        or fail("no PR found for %s" % (args.pr or "worktree-" + args.task))
    commits, merges = None, []
    if args.final:
        print("Scope: whole diff; final review.\n")
    elif not args.no_diff:
        line, commits, merges = review_scope(root, pr)
        print(line + "\n")
    print("%s %s [%s%s]\n%s\n\n%s\n" % (pr.shown, pr.title, pr.state, ", draft" if pr.draft else "", pr.url, pr.body))
    if args.final:
        verdicts = [body.strip() for body in pr.comments if gate.VERDICT_MARKER.search(body)]
        print("Earlier verdicts:\n\n%s\n" % "\n\n".join(verdicts or ["none"]))
    if args.no_diff:
        return
    if commits is None:
        with explained("cannot read the diff of %s" % pr.url):
            print(host.diff(root, pr).strip())
    elif commits:
        print(must(["git", "show", "--stat", "--patch"] + commits, cwd=root))
    for merge in merges:
        print(merge_note(root, merge))


def cmd_fetch(_args) -> None:
    print(with_origin(["fetch", "--prune", "origin"], repo_here()) or "fetched")


def files_of(root: str, pr: host.PullRequest) -> List[str]:
    with explained("cannot read the files of %s" % pr.shown):
        return host.files(root, pr)


def cmd_tier(args) -> None:
    root = repo_here(args)
    contract = lib.load_contract(lib.main_checkout(root))
    if args.pr:
        files = files_of(root, find_pr(root, args.pr) or fail("cannot read PR %s" % args.pr))
    else:
        files = lib.changed_files(root, lib.base_ref(root, contract))
    print(gate.tier_floor(files, contract))


def cmd_check(args) -> None:
    root = repo_here()
    contract = lib.load_contract(root) or {}
    violations = checks.marker_violations(root, args.base or lib.base_ref(root, contract), contract.get("marker_ignore"))
    if violations:
        fail("stub or hack markers added:\n  " + "\n  ".join(violations))
    failure = scoped_tests_failure(root)
    if failure:
        fail(failure)
    print("ok")


def scoped_tests_failure(root: str) -> Optional[str]:
    """Runs the project's scoped tests unless they passed on this content, and says on stderr which of the two it was,
    because for some projects' tests this is the only place they run."""
    contract = lib.load_contract(root)
    if contract is None and os.path.exists(os.path.join(root, lib.CONTRACT_FILE)):
        fail("cannot read %s in %s, so the scoped tests cannot run" % (lib.CONTRACT_FILE, root))
    scoped = verify.scoped_command(root, contract)
    if not scoped:
        note("no scoped tests to run: %s has no `test_scoped`, or no file changed" % lib.CONTRACT_FILE)
        return None
    note("scoped tests: `%s`" % scoped)
    failure, seconds, reused, files_changed = verify.scoped_tests(
        root, scoped, verify.CALL_TEST_SECONDS, turn.CALL_WAIT_SECONDS)
    if seconds is not None:
        verify.record_seconds(root, seconds, passed=failure is None)
    if failure:
        return "scoped tests fail: `%s`\n%s" % (scoped, failure)
    if files_changed:
        note("scoped tests passed in %.0f s, but files changed while they ran, so the pass was not recorded: the files "
             "as they are now still need a run" % seconds)
    else:
        note("scoped tests already passed on this content" if reused else
             "scoped tests passed in %.0f s" % seconds)
    return None


def note(message: str) -> None:
    print("suede: " + message, file=sys.stderr, flush=True)


def cmd_check_body(args) -> None:
    lint = checks.lint_comment_body if args.comment else checks.lint_pr_body
    problems = lint(read_text(args.file))
    if problems:
        fail("body does not meet the format:\n  " + "\n  ".join(problems))
    print("ok")


def uncommitted(root: str) -> str:
    return must(["git", "diff", "--name-only", "HEAD"], cwd=root)


def refuse_uncommitted(root: str) -> None:
    changed = uncommitted(root)
    if changed:
        fail("nothing pushed: these tracked files have uncommitted changes, so the tests would not run on what is "
             "pushed. Commit them, then run `suede pr` again:\n  " + "\n  ".join(changed.splitlines()))


def test_before_push(root: str) -> None:
    refuse_uncommitted(root)
    untracked = must(["git", "ls-files", "--others", "--exclude-standard"], cwd=root)
    if untracked:
        note("not in the PR, because git does not track them:\n  " + "\n  ".join(untracked.splitlines()))
    head = must(["git", "rev-parse", "HEAD"], cwd=root)
    failure = scoped_tests_failure(root)
    if failure:
        fail("nothing pushed: " + failure)
    if must(["git", "rev-parse", "HEAD"], cwd=root) != head:
        fail("nothing pushed: the branch got a new commit while the tests ran. Run `suede pr` again")
    refuse_uncommitted(root)


def push_branch(root: str) -> None:
    """Pushes HEAD and records its content, so that the Stop hook leaves the full tests to CI. A draft can be pushed
    with uncommitted changes; CI never sees those, so nothing is recorded."""
    content = None if uncommitted(root) else lib.fingerprint(root)
    with_origin(["push", "origin", "HEAD"], root)
    if content:
        with lib.changed_state(lib.root_key(root)) as state:
            state["pushed"] = content


def with_closing_line(root: str, body: str, issue: host.Id) -> str:
    """The body with the line that closes the issue at the end of `## What`, unless that section already closes it."""
    if host.closes(root, checks.pr_sections(body).get("What", ""), issue):
        return body
    lines = body.split("\n")
    start = next((index for index, line in enumerate(lines) if line.strip() == "## What"), None)
    if start is None:
        return body
    end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    lines.insert(end, host.closing_line(issue))
    return "\n".join(lines)


def cmd_pr(args) -> None:
    by_person = not lib.in_claude_session()
    if not by_person and not (args.title and args.body_file):
        fail("`suede pr` needs --title and --body-file; only a person can leave them out")
    root = repo_here()
    contract = lib.load_contract(lib.main_checkout(root))
    branch = lib.current_branch(root)
    protected = lib.protected_branches(contract)
    if not branch or branch in protected:
        fail("Run suede pr from inside a task. Try suede go." if by_person else
             "open PRs from a task branch, not from `%s`" % (branch or "a detached HEAD"))
    project, task, base = lib.project_name(root), lib.task_name(root), lib.base_ref(root, contract)
    without_flags = not (args.title or args.body_file)
    with explained("nothing pushed"):
        earlier = host.pull_request_from(root)
    # A person may have edited the title and description of an open one on the host's page.
    keeps_words = without_flags and earlier and earlier.state == host.OPEN
    if keeps_words and earlier.draft == args.draft and earlier.head == must(["git", "rev-parse", "HEAD"], cwd=root):
        fail("This one already has a pull request. Try suede merge.\n%s" % earlier.url)
    issue = next((record["issue"] for _, record in build_records(project, task) if record.get("issue")),
                 finish.branch_issue(root, branch))
    if not (args.title and args.body_file) and not must(["git", "rev-list", "--no-merges", base + "..HEAD"], cwd=root):
        fail("nothing to review: `%s` has no commits ahead of %s" % (branch, base))
    title = args.title or finish.default_title(root, base, issue)
    body = read_text(args.body_file) if args.body_file else finish.default_body(root, base, args.draft)
    if issue:
        body = with_closing_line(root, body, issue)
    problems = checks.lint_pr_body(body)
    if problems:
        fail("PR description does not meet the format:\n  " + "\n  ".join(problems))
    task_id = lib.find_task(project, task)
    if lib.git(["rev-list", "--count", base + "..HEAD"], root)[1] == "0":
        if not args.draft:
            fail("nothing to review: `%s` has no commits ahead of %s" % (branch, base))
        must(["git", "commit", "--allow-empty", "-m", "Stop: %s" % task], cwd=root,
             env=commit_environment(root))
    if not args.draft:
        test_before_push(root)
        if without_flags and verify.scoped_command(root, lib.load_contract(root)):
            print("\u2713 Tests passed")
    declared = args.tier or gate.current_tier((load_tasks().get(task_id) or {}).get("tier"))
    floor = gate.tier_floor(lib.changed_files(root, base), contract)
    tier = gate.effective_tier(declared, floor)
    body = "%s\n\n<!-- suede: tier=%s task=%s -->\n" % (body.rstrip(), tier, task)
    push_branch(root)
    head = must(["git", "rev-parse", "HEAD"], cwd=root)
    existing = earlier if keeps_words or not without_flags else None
    with explained("pushed %s, but its PR is not up to date" % branch):
        if existing:
            host.update_pull_request(root, existing, None if keeps_words else (title, body), args.draft)
        pr = existing or host.open_pull_request(root, title, body, branch, protected[0], args.draft)
        if without_flags:
            print("\u2713 %s the pull request" % ("Updated" if existing else "Opened"))
        host.mark_gate(root, head, False, GATE_WAITING)
    update_task(task_id, status="pr_open", pr_url=pr.url, pr_opened=int(time.time()), pr_head=head, tier=tier,
                draft=args.draft, **ledger.reference(pr))
    lib.log_event("pr_opened", task_id=task_id, project=project, task=task, tier=tier, url=pr.url, draft=args.draft,
                  **ledger.reference(pr))
    print("%s%s\ntier: %s%s" % (pr.url, " (draft)" if args.draft else "", tier,
                                " (raised from %s by the changed files)" % declared
                                if declared and declared != tier else ""))


def body_in_own_worktree(body_file: str) -> str:
    """The real path of the verdict body file, which must be in this session's worktree: any sandboxed session can
    write to `$TMPDIR`, and the guard keeps other tasks' sessions out of this worktree."""
    worktree = os.path.realpath(lib.repo_root(os.getcwd()) or os.getcwd())
    resolved = os.path.realpath(body_file)
    if not resolved.startswith(worktree + os.sep):
        fail("nothing posted or logged: the verdict body file must be inside this session's own worktree, %s, where "
             "no other session can change it; %s is %s. Write it there and run `suede verdict` again"
             % (worktree, body_file, resolved))
    return resolved


def cmd_verdict(args) -> None:
    root = repo_here(args)
    with open(body_in_own_worktree(args.body_file), "rb") as handle:
        body = handle.read()
    text = body.decode("utf-8")
    problems = checks.lint_comment_body(text)
    if problems:
        fail("review comment does not meet the format:\n  " + "\n  ".join(problems))
    session = lib.task_name(os.getcwd())
    tester = session.startswith(lib.WORKTREE_PREFIXES["test"])
    if args.result == "blocked" and not tester:
        fail("`blocked` is a hands-on test result; only a tester session, in a tester- worktree, records it")
    if not tester and not session.startswith(lib.WORKTREE_PREFIXES["review"]):
        fail("`suede verdict %s` records a review, which only a reviewer session in a review- worktree does; "
             "this session is in %s" % (args.result, session))
    if tester and args.raised:
        fail("--raise is the reviewer's mark; a hands-on test records pass, fail or blocked")
    if tester and args.result == "pass" and NOTHING_DRIVEN.search("\n".join(checks.visible_lines(text))):
        fail("nothing posted or logged: a pass means you drove the scenarios, and this result says nothing was "
             "driven. Record `blocked` with the reason instead: `suede verdict blocked --pr %s --body-file <file>`"
             % args.pr)
    role = "test" if tester else "review"
    project = lib.project_name(root)
    task_id = dispatched_session(root, project, session, role)
    pr = find_pr(root, args.pr) or fail("cannot read PR %s" % args.pr)
    task = pr_task(pr.branch)
    if session != lib.WORKTREE_PREFIXES[role] + task:
        fail("PR %s is task `%s`; this session is %s, so it cannot record the PR's %s"
             % (pr.shown, task, session, "hands-on test" if tester else "review"))
    text_hash = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    elsewhere = ledger.verdict_with_text(ledger.read_events(), text_hash, pr.url)
    if elsewhere:
        fail("this text is already recorded as a verdict on PR %s (%s); write PR %s's verdict fresh, about its own diff"
             % (ledger.pr_of(elsewhere)[1], elsewhere["url"], pr.shown))
    try:
        attested = attestation.use(task_id, load_tasks()[task_id].get("session"), args.pr, args.result, args.raised,
                                   attestation.digest(body))
    except (LookupError, OSError) as missing:
        fail("nothing posted or logged: %s. The guard issues one attestation, good for %d seconds and one use, when "
             "the session `suede dispatch` bound to %s runs a plain `/usr/local/suede/bin/suede verdict` from it "
             "with this PR, result, --raise and body file" % (missing, attestation.FRESH_SECONDS, session))
    marker = gate.TEST_MARKER if tester else gate.REVIEW_MARKER
    markers = marker % (args.result, pr.head) + ("\n" + gate.RAISE_MARKER if args.raised else "")
    with explained("nothing posted or logged"):
        host.comment_on(root, pr, "%s\n%s\n" % (markers, text.strip()))
    update_task(task_id, status="tested" if tester else "reviewed", verdict=args.result)
    visible = checks.visible_lines(text)
    findings = sum(1 for line in visible if NUMBERED_LINE.match(line))
    lib.log_event(role + "_verdict", result=args.result, url=pr.url, project=project, task=task, findings=findings,
                  notes=count_notes(visible), sha=pr.head, raised=None if tester else args.raised,
                  text_hash=text_hash, attestation=attested["id"], session=attested["session"],
                  **ledger.reference(pr))
    print("recorded %s%s for %s" % ("hands-on test " if tester else "", args.result, pr.head[:8]))


def dispatched_session(root: str, project: str, session: str, role: str) -> str:
    """The id of the `role` task `suede dispatch` recorded for this session, which must run in the worktree dispatch
    started for it in `root`'s repository; a folder merely named like one is not that session."""
    here = os.getcwd()
    repo = lib.main_checkout(root)
    if lib.main_checkout(here) != repo:
        fail("`suede verdict` records only from a session `suede dispatch` started; %s is not a worktree of %s"
             % (lib.repo_root(here) or here, repo))
    task_id = lib.find_task(project, session)
    if not task_id:
        fail("no `suede dispatch --role %s` of task `%s` started %s, so it cannot record a verdict"
             % (role, session[len(lib.WORKTREE_PREFIXES[role]):], session))
    started = os.path.join(load_tasks()[task_id]["repo"], lib.WORKTREES_DIR, session)
    if lib.repo_root(here) != started:
        fail("%s is not the worktree `suede dispatch` started for %s (%s)" % (lib.repo_root(here), session, started))
    return task_id


def pr_task(branch: str) -> str:
    """The task whose pull request comes from the branch."""
    return branch[len("worktree-"):] if branch.startswith("worktree-") else branch


def count_notes(visible: List[str]) -> int:
    """The `- ` bullets that directly follow the first `Notes:` line."""
    start = next((index + 1 for index, line in enumerate(visible) if NOTES_HEADING.match(line)), len(visible))
    count = 0
    for line in visible[start:]:
        if not NOTE_LINE.match(line):
            break
        count += 1
    return count


def ci_checks(root: str, pr: host.PullRequest) -> List[host.Check]:
    with explained("cannot read the CI checks of %s" % pr.shown):
        return host.checks(root, pr)


def ci_interval(checks_run: List[host.Check]) -> Optional[clock.Interval]:
    """From the first start to the last finish of the checks, or None while one is pending or when none ran."""
    ran = [(check.started, check.completed) for check in checks_run if check.started and check.completed]
    if not ran or any(check.bucket == "pending" for check in checks_run):
        return None
    return min(started for started, _ in ran), max(completed for _, completed in ran)


LOG_TAIL_LINES = 80
COLOUR = re.compile(r"\x1b\[[0-9;]*m")


def latest_record(marker, comments: List[str]) -> Optional[Tuple[str, str, str]]:
    """The (result, sha, comment text without the marker) the marker last recorded."""
    for body in reversed(comments):
        found = list(marker.finditer(body))
        if found:
            result, sha = found[-1].groups()
            return result, sha, marker.sub("", body).strip()
    return None


def shown_record(label: str, record: Optional[Tuple[str, str, str]], standing: Optional[gate.Standing],
                 head: str, base: str) -> str:
    if not record:
        return "%s: none recorded" % label
    result, sha, text = record
    if standing and standing.merges:
        return "%s\n%s" % (carried_note(label, standing, head, base), text)
    where = "head" if sha == head else "older than head %s" % head[:8]
    return "%s: %s on %s (%s)\n%s" % (label, result, sha[:8], where, text)


def failing(bucket: str) -> bool:
    return bucket not in gate.PASSING_BUCKETS and bucket != "pending"


def ci_summary(buckets: List[str]) -> str:
    if any(failing(bucket) for bucket in buckets):
        return "failing"
    return "pending" if "pending" in buckets else "passing"


def failed_step_log(root: str, check: host.Check) -> str:
    try:
        return host.failed_log(root, check, LOG_TAIL_LINES)
    except host.Failure as failure:
        return "cannot read the log: %s" % failure


def failed_names(checks_run: List[host.Check]) -> List[str]:
    return [check.name for check in checks_run if failing(check.bucket)]


def failed_logs(root: str, checks_run: List[host.Check]) -> List[str]:
    return ["Log: %s\n%s" % (check.name, failed_step_log(root, check)) for check in checks_run if failing(check.bucket)]


class TestLog(NamedTuple):
    check: str
    lines: List[str]
    trouble: str  # why it cannot be read, if so


def test_log(root: str, check: host.Check) -> TestLog:
    """What the tests in one of Suede's own CI checks printed, without colours."""
    try:
        return TestLog(check.name, [COLOUR.sub("", line) for line in host.checks_log(root, check)], "")
    except host.Failure as failure:
        return TestLog(check.name, [], "cannot read the log: %s" % failure)


def tests_line(logs: List[TestLog]) -> str:
    """Every test summary in the logs. One of several logs that has none is named."""
    parts = []
    for log in logs:
        missing = log.trouble or "no test summary line in this run's log"
        parts += summaries.in_lines(log.lines) or [missing if len(logs) == 1 else "%s: %s" % (log.check, missing)]
    return "Tests: " + " \u00b7 ".join(parts)


def tail_of(lines: List[str]) -> str:
    left_out = len(lines) - LOG_TAIL_LINES
    return "\n".join((["(%d lines left out)" % left_out] if left_out > 0 else []) + lines[-LOG_TAIL_LINES:])


def cmd_results(args) -> None:
    session = lib.task_name(os.getcwd())
    if session.startswith(lib.WORKTREE_PREFIXES["test"]):
        fail("`suede results` shows reviews and CI, which a tester must not see; this session is in the %s worktree"
             % session)
    reviewer = session.startswith(lib.WORKTREE_PREFIXES["review"])
    root = repo_here(args)
    pr = find_pr(root, args.pr) or fail("no PR found for %s" % args.pr)
    head, base, comments = pr.head, pr.base, pr.comments
    review, test = standing_results(root, pr)
    checks_run = ci_checks(root, pr)
    print("%s %s [%s%s]\n%s\nhead %s\n" % (pr.shown, pr.title, pr.state, ", draft" if pr.draft else "", pr.url,
                                          head[:8]))
    with explained("cannot compare the branch with %s" % pr.shown):
        ahead = host.round_line(root, pr)
    if ahead:
        print(ahead + "\n")
    if pr.state == host.MERGED and not merged_through_gate(root, pr):
        print(outside_gate_line(root, pr, review, test, checks_run) + "\n")
    print(shown_record("Review", latest_record(gate.VERDICT_MARKER, comments), review, head, base) + "\n")
    if not reviewer:
        print(shown_record("Hands-on test", latest_record(gate.TEST_RESULT_MARKER, comments), test, head, base) + "\n")
    print(ledger.time_line(ledger.read_events(), pr.url, ci_interval(checks_run)) + "\n")
    if not checks_run:
        print("CI: " + (host.ci_gaps(root, pr, checks_run) or ["no checks reported"])[-1])
        return
    ci = ci_summary([check.bucket for check in checks_run])
    own = [check for check in checks_run if check.is_suedes]
    wants_logs = ci == "passing" or args.log
    test_logs = [test_log(root, check) for check in own if wants_logs and check.bucket in gate.PASSING_BUCKETS]
    if ci == "passing" and not own:
        test_logs = [TestLog("suede-ci", [], "cannot read the log: no `suede-ci` check ran")]
    print("CI: " + ci)
    if ci == "passing":
        print(tests_line(test_logs))
    for check in checks_run:
        print("  %-8s %s" % (check.bucket, check.name))
    if args.log:
        logs = failed_logs(root, checks_run)
        logs += ["Log: %s\n%s" % (log.check, log.trouble or tail_of(log.lines)) for log in test_logs]
        logs += ["Log: %s has not ended; its log comes when the run ends" % check.name for check in own
                 if check.bucket == host.PENDING]
        print("".join("\n%s\n" % log for log in logs), end="")


def merged_through_gate(root: str, pr: host.PullRequest) -> bool:
    """Whether `suede merge` merged the PR: the host shows on its head that the gate passed, or, for a PR merged before
    Suede showed that, the ledger recorded the merge."""
    with explained("cannot read the commit statuses of %s" % pr.head[:8]):
        if host.shows_gate_passed(root, pr.head):
            return True
    return any(event["event"] == "merged" and event["url"] == pr.url for event in ledger.read_events())


def outside_gate_line(root: str, pr: host.PullRequest, review: Optional[gate.Standing],
                      test: Optional[gate.Standing], checks_run: List[host.Check]) -> str:
    """Which of the gate's checks the merged head lacked; the hands-on test counts only for an R0 PR."""
    sensitive = gate.declared_tier(pr.body) == gate.SENSITIVE or gate.raised_in(pr.comments)
    parts = [("review", gate.passed(review)),
             ("CI", bool(checks_run) and ci_summary([check.bucket for check in checks_run]) == "passing")]
    if sensitive:
        parts.insert(1, ("hands-on test", gate.passed(test)))
    missing = [name for name, ok in parts if not ok]
    line = "Merged outside the Suede gate: %s; " % host.gate_trace(root, pr.head)
    if missing:
        return line + "missing on that commit: " + ", ".join(missing)
    names = [name for name, _ in parts]
    return line + "%s and %s had passed on that commit" % (", ".join(names[:-1]), names[-1])


TREE_ID = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")


def issue_labels(issue: host.Issue) -> str:
    return ", ".join(issue.labels) or "none"


def issue_line(issue: host.Issue, with_state: bool) -> str:
    state = issue.state + " " if with_state else ""
    return "%s %s%s | labels: %s | milestone: %s" % (issue.shown, state, issue.title, issue_labels(issue),
                                                     issue.milestone or "none")


def issue_in_full(issue: host.Issue) -> str:
    parts = ["%s %s\nState: %s\nLabels: %s\nMilestone: %s\nURL: %s" % (
        issue.shown, issue.title, issue.state, issue_labels(issue), issue.milestone or "none", issue.url),
        issue.body.rstrip("\n") or "No description."]
    parts += ["Comment by %s on %s:\n%s" % (comment.author, comment.written, comment.body.rstrip("\n"))
              for comment in issue.comments] or ["No comments."]
    return "\n\n".join(parts)


def read_issue(ident: host.Id, root: str, whole: bool = False) -> host.Issue:
    with explained("issue %s" % host.shown(ident)):
        try:
            return host.issue(root, host.resolved(root, ident), whole)
        except host.IsPullRequest as mistaken:
            fail(str(mistaken))


def cmd_issues(args) -> None:
    root = repo_here(args)
    at_night = night.is_night_session(claude_session())
    if args.number is not None:
        if args.all or args.bodies:
            fail("give either an issue number or --all/--bodies, not both")
        issue = read_issue(args.number, root, whole=True)
        if at_night and not night.owner_wrote_all(issue):
            fail("issue %s is hidden from the night session: it has a body or comment by someone other than the repo "
                 "owner" % issue.shown)
        print(issue_in_full(issue))
        return
    with explained("issues"):
        found = host.issues(root, closed_too=args.all, whole=at_night or args.bodies)
    issues = [issue for issue in found if night.owner_wrote_all(issue)] if at_night else found
    if len(issues) < len(found):
        print("%s hidden: a body or comment is by someone other than the repo owner"
              % counted_noun(len(found) - len(issues), "issue"))
    if not issues:
        print("No issues, open or closed." if args.all else "No open issues.")
        return
    if args.all:
        count = counted_noun(len(issues), "issue") + ", open and closed"
    else:
        count = counted_noun(len(issues), "open issue")
    if args.bodies:
        print("\n\n".join([count] + [issue_in_full(issue) for issue in issues]))
        return
    print("\n".join([count] + [issue_line(issue, args.all) for issue in issues]))


def cmd_issue_create(args) -> None:
    refuse_in_worker("issue-create")
    root = repo_here(args)
    if not args.title.strip():
        fail("the issue title is empty; nothing was created")
    body_file = os.path.abspath(args.body_file)
    try:
        with open(body_file, "rb") as handle:
            body = handle.read()
    except OSError as error:
        fail("cannot read the body file %s: %s; nothing was created" % (body_file, error.strerror))
    if not body.strip():
        fail("the body file %s is empty; nothing was created" % body_file)
    if not args.duplicate_ok:
        with explained("issue not created"):
            open_issues = host.open_issues(root)
        for existing in open_issues:
            if existing.title == args.title:
                fail("an open issue already has this title: %s %s; nothing was created (--duplicate-ok files it anyway)"
                     % (existing.shown, existing.url))
    with explained("issue not created"):
        created = host.create_issue(root, args.title, body_file, args.label or [])
    print("%s %s" % (created.shown, created.url))


def cmd_issue_close(args) -> None:
    refuse_in_worker("issue-close")
    root = repo_here(args)
    args.issue, args.duplicate_of = (resolved(root, ident, "issue not closed")
                                     for ident in (args.issue, args.duplicate_of))
    shown = host.shown(args.issue)
    if args.duplicate_of == args.issue:
        fail("issue %s cannot be a duplicate of itself; nothing changed" % shown)
    issue = read_issue(args.issue, root)
    if issue.state != host.OPEN:
        fail("issue %s is already closed; nothing changed" % shown)
    with explained("issue %s not closed" % shown):
        if args.fixed_by:
            pr = merged_fix(root, host.resolved(root, args.fixed_by), shown)
            host.close_issue(root, args.issue, "completed", comment="Fixed by %s." % pr.shown)
            said = "as completed, fixed by %s" % pr.shown
        else:
            other = read_issue(args.duplicate_of, root)
            host.close_issue(root, args.issue, duplicate_of=other.id, comment="Duplicate of %s." % other.shown)
            said = "as a duplicate of %s" % other.shown
    print("closed %s %s: %s" % (shown, said, issue.url))


def merged_fix(root: str, ident: host.Id, issue: str) -> host.PullRequest:
    """The merged pull request that is said to fix the issue."""
    pr = host.pull_request(root, ident)
    if not pr:
        host.issue(root, ident)
        fail("%s is an issue, not a pull request; issue %s stays open" % (host.shown(ident), issue))
    if pr.state != host.MERGED:
        fail("PR %s is %s, not merged; issue %s stays open"
             % (pr.shown, "open" if pr.state == host.OPEN else "closed without merging", issue))
    return pr


def at_a_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def built_by_claude(project: str, task: str, events: List[dict]) -> bool:
    """Whether a worker was ever started to build the task."""
    return bool(build_records(project, task)) or any(
        event.get("event") == "task_dispatched" and event.get("project") == project and event.get("task") == task
        and event.get("role", "build") == "build" for event in events)


def refuse_unreviewed(pr: host.PullRequest) -> None:
    """A person says yes at their own terminal; the flag alone is not a yes."""
    if not at_a_terminal():
        fail("not merged: --without-review works only at a terminal, where a person can type it")
    note("merging %s without a review" % pr.shown)


def merge(args, automatic: bool) -> Tuple[str, host.PullRequest]:
    """Merges the pull request and returns the checkout with what the host said of it."""
    without_review = getattr(args, "without_review", False)
    if without_review:
        person_only("merge --without-review")
    if automatic or lib.in_claude_session():
        refuse_in_worker("automerge" if automatic else "merge")
    tonight = night_here()
    root = repo_here(args)
    contract = lib.load_contract(lib.main_checkout(root))
    audit.run(root)
    pr = find_pr(root, args.pr) or fail("cannot read PR %s" % args.pr)
    with explained("not merged"):
        # The gate has passed already, and the merge is on the base. Only what follows it is left.
        landed = host.landed(root, pr)
    checks_run = ci_checks(root, pr)
    project, comments, events = lib.project_name(root), pr.comments, ledger.read_events()
    results = [ledger.attested_results(events, "review_verdict", pr.url),
               ledger.attested_results(events, "test_verdict", pr.url),
               gate.results(gate.VERDICT_MARKER, comments), gate.results(gate.TEST_RESULT_MARKER, comments)]
    review, test, posted_review, posted_test = standings(root, pr, results)
    task = pr_task(pr.branch)
    recorded = gate.Recorded(task, ledger.dispatched_tier(events, project, task),
                             ledger.raised(events, pr.url) or gate.raised_in(comments))
    files = files_of(root, pr)
    tier = gate.merge_tier(files, contract, pr.body, recorded)
    buckets = [check.bucket for check in checks_run]
    judged = {"state": pr.state, "isDraft": pr.draft, "body": pr.body}  # what gate.py reads
    blockers = gate.merge_blockers(judged, buckets, review, posted_review)
    unreviewed = blockers and not automatic and not lib.in_claude_session() \
        and gate.may_go_unreviewed(built_by_claude(project, recorded.task, events), recorded.raised, results)
    if unreviewed:
        blockers = gate.pr_blockers(judged, buckets)
    if pr.state == host.OPEN:
        blockers += host.ci_gaps(root, pr, checks_run) + base_blockers(root, pr, tier)
    base_sha = None
    if automatic:
        base_sha = fetched(root, pr.base)
        held = standard_hold(root, contract, project, pr.base, events)
        blockers += gate.automerge_blockers(judged, files, contract, recorded, held)
        if tonight:
            blockers += night_merge_blockers(root, contract, pr, tonight)
    elif not unreviewed:
        blockers += gate.hands_on_blockers(tier, test, args.without_test, posted_test)
    carried = "".join("\n" + carried_note(label, standing, pr.head, pr.base)
                      for label, standing in (("Review", review), ("Hands-on test", None if automatic else test))
                      if standing and standing.merges)
    if landed:
        blockers, unreviewed = [], False
    if blockers:
        if tonight:
            lib.log_event("night_merge_refused", night=tonight["id"], url=pr.url, blockers=blockers,
                          **ledger.reference(pr))
        fail("not merged: %s\n  - %s%s" % (pr.url, "\n  - ".join(blockers), carried))
    if unreviewed and not without_review:
        needs_a_yes("Pull request %s had no review." % pr.shown, "--without-review")
    if unreviewed:
        refuse_unreviewed(pr)
    with explained("not merged"):
        host.mark_gate(root, pr.head, True, GATE_WAIVED if unreviewed else GATE_PASSED)
        try:
            host.merge(root, pr)
        except host.Unfinished as unfinished:
            fail(str(unfinished))
    for key, value in load_tasks().items():
        if value.get("pr_url") == pr.url:
            update_task(key, status="merged", merged=int(time.time()))
    end_builders(project, task, lib.main_checkout(root))
    ci = ci_interval(checks_run)
    lib.log_event("merged", url=pr.url, project=project, task=task, tier=tier, automatic=automatic, base_sha=base_sha,
                  night=tonight and tonight["id"], ci_started=ci and ci[0], ci_seconds=ci and ci[1] - ci[0],
                  **ledger.reference(pr))
    how = "automatically, " + tier if automatic else "on your say-so"
    if not automatic and args.without_test:
        how += ", without a hands-on test"
    if unreviewed:
        how += ", without a review"
    print("merged %s (%s)%s" % (pr.url, how, carried))
    if automatic and tier == gate.STANDARD:
        print("revert: " + revert_command(root, pr))
        print(drift_line(root, project, pr.base))
    print(pull_project(lib.main_checkout(root), pr.base))
    if pr.base == lib.protected_branches(contract)[0] and releases.publish_command(root, "origin/" + pr.base):
        print("Not out yet: `suede publish %s` releases and publishes what has merged." % project)
    return root, pr


def night_merge_blockers(root: str, contract: Optional[dict], pr: host.PullRequest, tonight: dict) -> List[str]:
    blockers = night.automerge_blockers(tonight, pr.url, ledger.read_events(), int(time.time()))
    if contract != contract_on_origin(root, pr.base):
        blockers.append("suede.json in the checkout differs from origin's %s, and the gate read the checkout's"
                        % pr.base)
    return blockers


def base_blockers(root: str, pr: host.PullRequest, tier: str) -> List[str]:
    """What the PR's base, as origin has it now, holds against merging the PR's head commit."""
    with_origin(["fetch", "origin", pr.branch, pr.base], root)
    red = red_runs_on(root, pr.base, "not merged")
    with explained("not merged: cannot compare the branch with %s" % pr.base):
        behind_by = host.behind_by(root, pr.base, pr.head)
    return gate.base_blockers(pr.base, tier, behind_by, red, conflicted_files(root, pr.base, pr.head))


def red_runs_on(root: str, base: str, refusal: str) -> List[str]:
    """The URLs of the runs that make CI red on origin's `base`, which is already fetched. `refusal` says what does
    not happen when the host cannot say."""
    with explained("%s: cannot read CI runs on %s" % (refusal, base)):
        return host.red_runs(root, base)


def conflicted_files(root: str, base: str, head: str) -> List[str]:
    """The files git cannot merge between origin's `base` and `head`.

    `git merge-tree` exits 1 for a conflict and for a commit it cannot read; only a conflict prints a tree id first.
    """
    code, output, errors = lib.read(["git", "merge-tree", "--write-tree", "--name-only", "--no-messages",
                                     "origin/" + base, head], cwd=root, timeout=30)
    if code == 0:
        return []
    tree, *files = output.splitlines() or [""]
    if code != 1 or not TREE_ID.match(tree):
        fail("not merged: cannot tell whether %s conflicts with %s:\n%s"
             % (head[:8], base, lib.tail(output + errors)))
    return files


def pull_project(checkout: str, base: str) -> str:
    """Fast-forwards a project's main checkout to origin's `base`. It overwrites none of the owner's uncommitted
    changes. Says what happened, and when it did not pull, the command to run."""
    branch = lib.current_branch(checkout)
    if branch != base:
        return "not pulled: %s is on %s, not %s\n  run: git -C %s switch %s && git -C %s pull --ff-only" % (
            checkout, branch or "a detached HEAD", base, checkout, base, checkout)
    try:
        git_access.run(["fetch", "origin", base], checkout)
    except git_access.Failure as failure:
        return "not pulled: %s" % failure
    code, _ = lib.git(["merge-base", "--is-ancestor", "HEAD", "origin/" + base], checkout)
    if code != 0:
        return "not pulled: %s has diverged from origin/%s\n  run: git -C %s pull --rebase" % (checkout, base,
                                                                                               checkout)
    merged = "origin/" + base
    code, output = fast_forward(checkout, merged)
    blocking = local_changes.found(checkout, merged) if code != 0 else []
    if blocking and all(each.brought for each in blocking):
        local_changes.take(checkout, blocking)
        code, output = fast_forward(checkout, merged)
        if code != 0:
            local_changes.put_back(checkout, blocking)
    elif blocking:
        return "not pulled: %s has local changes that the merge would overwrite: %s\n%s" % (
            checkout, ", ".join(each.path for each in blocking), local_changes.way_out(checkout, merged, blocking))
    if code != 0:
        return "not pulled: `git merge --ff-only %s` failed:\n%s" % (merged, lib.tail(output))
    _code, head = lib.git(["rev-parse", "--short=7", "HEAD"], checkout)
    return "pulled %s to %s" % (checkout, head)


def fast_forward(checkout: str, merged: str) -> Tuple[int, str]:
    """Unlike git by itself, it does not overwrite a file that git ignores."""
    return lib.run(["git", "merge", "--ff-only", "--no-overwrite-ignore", merged], cwd=checkout, timeout=120)


def fetched(root: str, branch: str) -> str:
    """Fetches `branch` from origin; returns the commit origin has it at."""
    with_origin(["fetch", "origin", branch], root)
    return must(["git", "rev-parse", "origin/" + branch], cwd=root)


def standard_hold(root: str, contract: dict, project: str, base: str, events: List[dict]) -> Optional[str]:
    """Why R1 does not merge automatically today in a switched-on repo, read from `base` as origin has it."""
    start = gate.switch_date(contract)
    if start is None:
        return None
    subjects = must(["git", "log", "--format=%s", "origin/" + base], cwd=root).splitlines()
    merges = [ledger.pr_of(event) + (datetime.date.fromtimestamp(event["ts"]),)
              for event in ledger.automatic_standard_merges(events, project)]
    with explained("cannot tell what %s reverted" % base):
        reverted = host.reverted(root, subjects)
    return gate.standard_hold(start, datetime.date.today(), merges, reverted, ledger.fix_tasks(events, project))


def revert_command(root: str, pr: host.PullRequest) -> str:
    """The commands that open a PR reverting a merged one, which suspends R1 automerge once it merges."""
    with explained("merged %s, but cannot read its merge commit to print the revert" % pr.url):
        return host.revert_command(root, pr)


def drift_since(root: str, project: str, base: str) -> Tuple[int, str, Optional[str]]:
    """The automatic R1 merges since the project's last drift check: how many, what the count runs from, and the
    range of commits on origin's `base` from just before the first of them."""
    merges, checked = ledger.since_drift_check(ledger.read_events(), project)
    since = "the last drift check" if checked else "R1 automerge began"
    if not merges:
        return 0, since, None
    return len(merges), since, "%s..%s" % (merges[0]["base_sha"][:8], fetched(root, base)[:8])


def drift_line(root: str, project: str, base: str) -> str:
    count, since, span = drift_since(root, project, base)
    merges = counted_noun(count, "automatic R1 merge")
    if count % DRIFT_REVIEW_EVERY:
        return "drift: %s since %s" % (merges, since)
    return ("drift review due: %s since %s; review %s, then `suede drift --project %s --checked`"
            % (merges, since, span, project))


def cmd_drift(args) -> None:
    refuse_in_worker("drift")
    root = repo_here(args)
    project = lib.project_name(root)
    base = lib.protected_branches(lib.load_contract(lib.main_checkout(root)))[0]
    if args.checked:
        sha = fetched(root, base)
        lib.log_event("drift_checked", project=project, sha=sha)
        print("drift check recorded at %s; the count starts again" % sha[:8])
        return
    count, since, span = drift_since(root, project, base)
    if not count:
        print("0 automatic R1 merges since %s; nothing to review" % since)
        return
    print("%s since %s\nrange: %s" % (counted_noun(count, "automatic R1 merge"), since, span))


def cmd_night_start(args) -> None:
    refuse_in_worker("night start")
    now, last, place = int(time.time()), night.latest(), night.keepers_place()
    if not place:
        fail("the night that began at %s %s" % (night.shown_time(last["started"]), "is over, but its keeper is still "
             "ending it; try again in a minute" if night.is_over(last, now) else "is still on; `suede night stop` "
             "ends it"))
    if "'AC Power'" not in must(["pmset", "-g", "batt"]):
        fail("no night started: the Mac runs on battery; plug it in and try again")
    deadline = night.next_at(args.until, now)
    projects = projects_for_the_night(deadline)
    if last and not night.is_over(last, now):
        print("the keeper of the night that began at %s was killed; ending that night first"
              % night.shown_time(last["started"]))
        night.stop(now)
        with night.one_at_a_time():
            stop_night_session(last)
        write_night_report(night.settled())
    tonight = night.begin(deadline, args.max_merges, projects, now)
    lib.log_event("night_started", night=tonight["id"], deadline=tonight["deadline"], max_merges=args.max_merges)
    start_keeper(tonight, place)
    with night.one_at_a_time():
        trouble = start_night_session(tonight, "the night began")
    print("the night is on until %s, with at most %s, in %s"
          % (night.shown_time(tonight["deadline"]), counted_noun(tonight["max_merges"], "merge"), ", ".join(projects)))
    if trouble:
        print("no session started yet: %s\nThe keeper tries again every %d minutes."
              % (trouble, night.RETRY_SECONDS // 60))


def projects_for_the_night(deadline: int) -> List[str]:
    """The registered projects that the night may build in; fails when there is none, with what each one lacks, or when
    Suede's login would end before the night does and one of them needs it."""
    qualified, lacking, events = [], [], ledger.read_events()
    for name in sorted(read_projects()):
        try:
            audit.run(project_repo(name))
            blockers = night_project_blockers(project_repo(name), name, events)
        except SystemExit as unreadable:  # one project that cannot be read does not hold up the others
            lacking.append("%s: %s" % (name, unreadable))
            continue
        if blockers[gate.ROUTINE]:
            lacking.append("%s:\n    - %s" % (name, "\n    - ".join(blockers[gate.STANDARD])))
        else:
            qualified.append(name)
    if any(map(wants_nights_on_tangled, read_projects().values())):
        trouble = tangled_login.trouble_before(deadline + night.FINISHING_HOURS * 3600)
        if trouble:
            fail("no night started: " + trouble)
    return qualified or fail("no night started: no project qualifies.\n  " + "\n  ".join(
        lacking or ["no project is registered"]))


def wants_nights_on_tangled(checkout: str) -> bool:
    contract = lib.load_contract(checkout)  # None until the project is set up
    return contract is not None and installation.is_on_tangled(checkout) \
        and night.switched_on(contract, datetime.date.today())


def start_keeper(tonight: dict, place: TextIO) -> None:
    """Starts the keeper in a session of its own, so that it outlives the command that started it. It inherits the lock
    on `place`, so that there is no moment without a keeper in which a second night could start."""
    with open(lib.state_path("nights", tonight["id"] + ".log"), "w") as log:
        subprocess.Popen([os.path.join(SOURCE_ROOT, "bin", "suede"), "night", "keep", "--place", str(place.fileno())],
                         pass_fds=[place.fileno()], start_new_session=True, stdin=subprocess.DEVNULL, stdout=log,
                         stderr=log)
    place.close()


def start_night_session(tonight: dict, why: str) -> Optional[str]:
    """Starts a fresh session and makes it the one that runs the night, or returns why none started. Hold
    `night.one_at_a_time` around it: the session can dispatch only once its id is recorded."""
    folder = home_checkout()
    # Claude Code moves a background session into a worktree before its first edit, where `suede dispatch` refuses.
    settings = {"env": {lib.NIGHT_MARKER: "1"}, "worktree": {"bgIsolation": "none"}}
    code, output = lib.run(["claude", "--bg", "-n", "night · " + tonight["id"][:10], "--model", NIGHT_MODEL,
                            "--permission-mode", "auto", "--settings", json.dumps(settings),
                            night.session_prompt(tonight)], cwd=folder, timeout=START_SECONDS)
    if code == 0:
        started, trouble = started_session(output, folder)
    else:
        started, trouble = None, (output.strip().splitlines() or ["`claude` exited %d" % code])[-1]
    if not started:
        unknown = BACKGROUNDED.search(output)
        if unknown:
            stop_background_session(unknown.group(1), folder)
        lib.log_event("night_session_failed", night=tonight["id"], error=trouble)
        return trouble
    night.hand_to(started)
    lib.log_event("night_session_started", night=tonight["id"], session=started, why=why)
    return None


def stop_background_session(short_id: str, cwd: str) -> None:
    """A session that does not stop does no harm: once it is not the night's newest, it can neither dispatch nor
    merge."""
    trouble = agents.stop(short_id, cwd)
    if trouble:
        note(trouble)


def stop_night_session(tonight: dict) -> None:
    """Stops the night's newest session, if it has one. Hold `night.one_at_a_time`, or a merge could be cut off before
    it is recorded."""
    for session_id in tonight["sessions"][-1:]:
        stop_background_session(session_id.split("-")[0], home_checkout())


def cmd_night_keep(args) -> None:
    keep_night(os.fdopen(args.place, "w"))


def keep_night(place: TextIO, clock=time.time, sleep=time.sleep) -> None:
    """Holds the Mac awake and keeps a session going until the night is over, then ends both and writes the report.

    `caffeinate` lets go by itself when the keeper dies, or hangs past the end of the night."""
    tonight, now = night.settled(), int(clock())
    awake = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid()), "-t",
                              str(night.finished_by(tonight) - now + KEEPER_TICK)])
    try:
        replace_lost_sessions(clock, sleep)
    finally:
        with night.one_at_a_time(wait=False) as free:
            if free:
                stop_night_session(night.settled())
        awake.terminate()
        awake.wait()
        place.close()
        write_night_report(night.settled())


def replace_lost_sessions(clock, sleep) -> None:
    """Returns when the night is over. `suede night start` has just tried to start the first session."""
    tonight, now = night.settled(), int(clock())
    tried_at = busy_at = now
    seen_before = None
    while not night.is_over(tonight, now):
        if night_workers(tonight):
            busy_at = now
        trouble = session_trouble(tonight, max(busy_at, tried_at), now)
        # Seen twice in a row, because Claude Code lists no sessions for a moment when its own service restarts.
        if trouble and seen_before and now - tried_at >= night.RETRY_SECONDS:
            with night.one_at_a_time(wait=False) as free:
                if free:
                    stop_night_session(tonight)
                    start_night_session(tonight, trouble)
                    tried_at = now
        seen_before = trouble
        sleep(KEEPER_TICK)
        tonight, now = night.settled(), int(clock())


def night_workers(tonight: dict) -> List[str]:
    """The task ids of the night's workers that are still at work."""
    return [key for key, task in load_tasks().items()
            if task.get("night") == tonight["id"] and shown_status(task) == "running"]


def session_trouble(tonight: dict, quiet_since: int, now: int) -> Optional[str]:
    """Why the night needs a fresh session, or None while its newest one is at work. `quiet_since` is when a worker
    last ran or a session was last started."""
    if not tonight["sessions"]:
        return "none had started"
    newest = tonight["sessions"][-1]
    listed, _ = agents.listed(home_checkout(), "--all")
    if listed is not None:
        state = next((entry.get("state") for entry in listed if entry.get("sessionId") == newest), None)
        if state in night.ENDED_STATES:
            return "the one before it " + night.ENDED_STATES[state]
    transcript = session.transcript_of(newest)
    in_background = session.pending_background(transcript)
    limit = night.BACKGROUND_SECONDS if any(in_background) else night.SILENT_SECONDS
    if now - quiet_since < limit or session.turned_since(transcript, now - limit):
        return None
    return "the one before it was silent for %d minutes" % (limit // 60)


def latest_night() -> dict:
    """The night a `suede night` command acts on: the last one, also when the owner runs it."""
    return night_here() or night.latest() or fail("no night was ever started")


def cmd_night_stop(_args) -> None:
    by_session, last, now = night_here(), latest_night(), int(time.time())
    if night.is_over(last, now):
        fail("the night that began at %s is already over" % night.shown_time(last["started"]))
    running = night_workers(last)
    if by_session and running:
        fail("the night's work is not done: %s still running; wait for it, or `suede close` a dead one"
             % ", ".join(running))
    night.stop(now, finished=bool(by_session))
    lib.log_event("night_stopped", night=last["id"])
    print("the night is stopped: nothing more is dispatched or merged, and the Mac may sleep within a minute\n")
    write_night_report(night.settled())


def cmd_night_skip(args) -> None:
    last = latest_night()
    reason = " ".join(args.reason.split())
    if not reason:
        fail("--reason is empty; nothing was recorded")
    args.issue = resolved(project_repo(args.project), args.issue, "nothing was recorded")
    lib.log_event("night_skipped", night=last["id"], project=args.project, issue=args.issue,
                  issue_shown=host.shown(args.issue), reason=reason)
    print("skipped %s %s: %s" % (args.project, host.shown(args.issue), reason))


def cmd_night_report(_args) -> None:
    write_night_report(night.latest() or fail("no night was ever started"))
    session_review.print_due()


def write_night_report(tonight: dict) -> None:
    """Writes the full report of `tonight` to its file and prints the summary."""
    events, tasks = ledger.read_events(), load_tasks()
    merged_tiers = {event["url"]: event["tier"] for event in events if event.get("event") == "merged"}
    merged, waiting = [], []
    for pick in night.picks(events, tonight["id"]):
        try:
            with explained("cannot read %s" % pick.url):
                pr = (host.pull_request(pick.repo, pick.pr) or fail("no PR found at %s" % pick.url)) \
                    if pick.url else None
            if pr and pr.state == host.MERGED:
                merged.append(night.Merged(pick, pr, merged_tiers.get(pick.url, pick.tier),
                                           revert_command(pick.repo, pr)))
                continue
        except SystemExit as unreadable:  # without the host, the report still says what the night did
            known = "merged, but no revert command" if pick.url in merged_tiers else "not known to be merged"
            waiting.append(night.Waiting(pick, None, "%s: %s; `suede night report` tries again" % (known, unreadable)))
            continue
        worker = [task for task in tasks.values() if task.get("night") == tonight["id"]
                  and (task["project"], task["task"]) == (pick.project, pick.task)][-1]
        waiting.append(night.Waiting(pick, pr, night.waiting_because(tonight, pick, pr, events, worker,
                                                                     shown_status(worker), last_message(worker))))
    projects = read_projects()
    trouble = tangled_login.known_trouble(time.time()) \
        if any(installation.is_on_tangled(projects.get(name, "")) for name in tonight["projects"]) else None
    short, full = night.report(tonight, merged, waiting, events, night.keeper_lives(), int(time.time()), trouble)
    path = lib.state_path("nights", tonight["id"] + ".md")
    with open(path, "w") as handle:
        handle.write("\n".join(full) + "\n")
    print("\n".join(short + ["Revert commands and scorecards: " + path]))


def cmd_merge(args) -> None:
    finish.after_merge(*merge(args, automatic=False))
    session_review.print_due()


def cmd_automerge(args) -> None:
    merge(args, automatic=True)
    session_review.print_due()


def cmd_ledger(args) -> None:
    since = time.time() - args.days * 86400
    counts, denials, prompts, tokens = {}, {}, {}, {}
    events = ledger.read_events()
    for event in events:
        if event.get("ts", 0) < since:
            continue
        kind = event.get("event")
        counts[kind] = counts.get(kind, 0) + 1
        key = "%s: %s" % (event.get("tool"), " ".join((event.get("input") or "").split()[:3]))
        if kind == "permission_denied":
            denials[key] = denials.get(key, 0) + 1
        elif kind == "permission_request":
            prompts[key] = prompts.get(key, 0) + 1
        elif kind == "session_end":
            project = event.get("project")
            tokens[project] = tokens.get(project, 0) + event.get("input_tokens", 0) + event.get("output_tokens", 0)
    sessions = max(1, counts.get("session_start", 0))
    print("last %d days: %d sessions, %d approval prompts (%.1f per session), %d auto mode denials, %d merges"
          % (args.days, counts.get("session_start", 0), counts.get("permission_request", 0),
             counts.get("permission_request", 0) / sessions, counts.get("permission_denied", 0),
             counts.get("merged", 0)))
    for label, table in (("most frequent prompts", prompts), ("most frequent denials", denials),
                         ("tokens by project", tokens)):
        top = sorted(table.items(), key=lambda item: -item[1])[:5]
        if top:
            print("%s:\n%s" % (label, "\n".join("  %6d  %s" % (count, name) for name, count in top)))
    for value in load_tasks().values():
        if value.get("pr_opened") and value.get("started", 0) >= since:
            actual = (value["pr_opened"] - value["started"]) // 60
            print("  task %s · %s %s/%s: estimated %sm, took %dm"
                  % (value["project"], value["task"], gate.current_tier(value["tier"]), value["size"], value["estimate_min"], actual))
    for line in ledger.report(events, since, reverted_on_main()):
        print(line)


def reverted_on_main() -> dict:
    """The PRs each project's local main has reverted, for projects whose repository is still there."""
    reverted = {}
    for project, repo in {value["project"]: value["repo"] for value in load_tasks().values()}.items():
        main = lib.protected_branches(lib.load_contract(repo))[0]
        code, output = lib.git(["log", "--format=%s", main], repo)
        if code != 0:
            print("reverts not read for %s: `git log %s` failed in %s" % (project, main, repo))
            continue
        try:
            reverted[project] = host.reverted(repo, output.splitlines())
        except host.Failure as failure:
            print("reverts not read for %s: %s" % (project, failure))
    return reverted


def install_file(source: str, target: str, mode: int = 0o644, overwrite: bool = True) -> None:
    if os.path.exists(target) and not overwrite:
        print("kept existing %s" % target)
        return
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copy(source, target)
    os.chmod(target, mode)
    print("wrote %s" % target)


def pull_request_template(root: str) -> Optional[str]:
    """The project's own, in any of the places and spellings that GitHub reads."""
    for folder in (".github", "", "docs"):
        path = os.path.join(root, folder)
        for name in sorted(os.listdir(path)) if os.path.isdir(path) else []:
            if os.path.splitext(name.lower())[0] == "pull_request_template":
                return os.path.join(path, name)
    return None


def install_hooks(root: str, overwrite: bool) -> None:
    code, elsewhere = lib.git(["config", "core.hooksPath"], root)
    if code == 0 and not overwrite:
        print("kept existing git hooks, which this project has in %s: Suede's own are not used" % elsewhere)
        return
    common = must(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root)
    for hook in ("pre-commit", "pre-push"):
        install_file(os.path.join(SOURCE_ROOT, "templates", hook), os.path.join(common, "hooks", hook), mode=0o755,
                     overwrite=overwrite)


def write_host(root: str, chosen: str) -> None:
    path = os.path.join(root, lib.CONTRACT_FILE)
    text = read_text(path)
    with open(path, "w") as handle:
        handle.write(text.replace("{", '{\n  "%s": "%s"%s' % (host_choice.SETTING, chosen, "," * bool(json.loads(text))),
                                  1))
    print("%s puts this project on Tangled. For GitHub, write \"%s\": \"%s\" there and run `suede init` again"
          % (path, host_choice.SETTING, host_choice.GITHUB))


def install_github_files(root: str, templates: str, overwrite: bool) -> None:
    workflows = os.path.join(root, ".github", "workflows")
    install_file(os.path.join(templates, "ci.yml"), os.path.join(workflows, "suede-ci.yml"), overwrite=overwrite)
    install_file(os.path.join(templates, "suede-gate.yml"), os.path.join(workflows, "suede-gate.yml"),
                 overwrite=overwrite)
    own_template = None if overwrite else pull_request_template(root)
    install_file(os.path.join(templates, "pull_request_template.md"),
                 own_template or os.path.join(root, ".github", "pull_request_template.md"), overwrite=overwrite)


def install_tangled_files(root: str, templates: str, overwrite: bool) -> None:
    target, base = os.path.join(root, ".tangled", "workflows", "suede-ci.yml"), \
        lib.protected_branches(lib.load_contract(root))[0]
    names_base = base != "main" and (overwrite or not os.path.exists(target))
    install_file(os.path.join(templates, "tangled-ci.yml"), target, overwrite=overwrite)
    if names_base:
        text = read_text(target)
        with open(target, "w") as handle:
            handle.write(text.replace("    branch: main\n", "    branch: %s\n" % json.dumps(base), 1))
    print("On Tangled all of a CI run has 5 minutes unless the spindle allows more, where it has 15 on GitHub. An "
          "executable %s runs before the checks: let it install what the project's commands need"
          % os.path.join(root, ".suede", "setup.sh"))


def ignore_worktrees(root: str) -> None:
    ignore = os.path.join(root, ".gitignore")
    lines = read_text(ignore).splitlines() if os.path.isfile(ignore) else []
    if ".claude/worktrees/" not in lines:
        with open(ignore, "a") as handle:
            handle.write(("\n" if lines and lines[-1] else "") + ".claude/worktrees/\n")


def cmd_init(args) -> None:
    root = lib.repo_root(os.path.realpath(os.path.expanduser(args.path)))
    if not root:
        fail("%s is not a git repository" % args.path)
    if args.hooks_only:
        install_hooks(root, overwrite=True)
        register_project(lib.main_checkout(root))
        return
    templates, scripts, overwrite = os.path.join(SOURCE_ROOT, "templates"), lib.SCRIPTS, not args.keep_existing
    is_settled = host_choice.is_settled(root)
    with explained("nothing was written"):
        on_tangled = not is_settled or host_choice.said_in(root) == host_choice.TANGLED
    if on_tangled and args.cloud:
        fail("nothing was written: --cloud is for GitHub projects. A cloud session gets its repository from GitHub, and "
             "Suede's key and login for Tangled are only on this Mac")
    install_file(os.path.join(templates, "suede.json"), os.path.join(root, "suede.json"), overwrite=False)
    if not is_settled:
        write_host(root, host_choice.TANGLED)
    (install_tangled_files if on_tangled else install_github_files)(root, templates, overwrite)
    install_file(os.path.join(scripts, "suede", "checks.py"), os.path.join(root, ".suede", "checks.py"),
                 overwrite=overwrite)
    install_hooks(root, overwrite)
    ignore_worktrees(root)
    if args.cloud:
        target = os.path.join(root, ".suede", "scripts")
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(scripts, target, ignore=shutil.ignore_patterns("__pycache__"))
        settings_path = os.path.join(root, ".claude", "settings.json")
        installation.write_json(settings_path, installation.deep_merge(
            installation.read_json(settings_path),
            installation.read_json(os.path.join(templates, "cloud-settings.json"))))
        print("wrote %s and %s for cloud sessions" % (target, settings_path))
    checkout = lib.main_checkout(root)
    register_project(checkout)
    trouble = tangled_login.trouble_in(checkout)
    if trouble:
        print(trouble)
    print("next: fill in suede.json, then commit these files on a task branch")


def tier_argument(value: str) -> str:
    if value in gate.FORMER_TIERS:
        raise argparse.ArgumentTypeError(gate.renamed_tier_message(value))
    return value


def clock_time(value: str) -> datetime.time:
    try:
        return datetime.datetime.strptime(value, "%H:%M").time()
    except ValueError:
        raise argparse.ArgumentTypeError("%s is not a time such as 07:00" % value)


def merge_cap(value: str) -> int:
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError("%s is not a whole number of merges, at least 1" % value)
    return int(value)


def add_night_verbs(commands: argparse.ArgumentParser) -> None:
    verbs = commands.add_subparsers(dest="action")
    verbs.required = True

    def add(name: str, handler, summary: str) -> argparse.ArgumentParser:
        verb = verbs.add_parser(name, help=summary, description=summary)
        verb.set_defaults(handler=handler)
        return verb

    start = add("start", cmd_night_start, "start a session that works through issues without the owner, and keep the Mac "
                                          "awake for it")
    start.add_argument("--until", default="07:00", type=clock_time, metavar="HH:MM",
                       help="nothing new starts after this time; default 07:00")
    start.add_argument("--max-merges", default=10, type=merge_cap, metavar="N", help="default 10")
    add("stop", cmd_night_stop, "end the night: nothing more is dispatched or merged")
    skip = add("skip", cmd_night_skip, "record why the night leaves an issue alone")
    skip.add_argument("--project", required=True)
    skip.add_argument("--issue", required=True, type=host_id)
    skip.add_argument("--reason", required=True)
    add("report", cmd_night_report, "what the last night merged, left waiting and skipped; also written to a file")
    keep = add("keep", cmd_night_keep, "what `start` leaves running for the night; not for use by hand")
    keep.add_argument("--place", required=True, type=int, help="the descriptor of the keeper's lock, held by `start`")


def add_repo_choice(sub: argparse.ArgumentParser, required: bool = False) -> None:
    where = sub.add_mutually_exclusive_group(required=required)
    where.add_argument("--repo")
    where.add_argument("--project", help="a registered project name, in place of --repo")


def host_id(text: str) -> host.Id:
    ident = host.id_in(text)
    if ident is None:
        raise argparse.ArgumentTypeError("%r is not the number, key or link of a PR or an issue" % text)
    return ident


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="suede", description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.required = True

    def add(name: str, handler, summary: str, *aliases: str):
        sub = commands.add_parser(name, help=summary, aliases=aliases)
        sub.set_defaults(handler=handler)
        return sub

    for module in (finish, notes, on_tangled, overview, projects, release, session_review, terminal):
        module.register(add)

    dispatch = add("dispatch", cmd_dispatch, "start a worker session in its own worktree")
    add_repo_choice(dispatch, required=True)
    dispatch.add_argument("--task", required=True, help="short slug; names the worktree, branch, and tab")
    dispatch.add_argument("--tier", required=True, type=tier_argument, choices=gate.TIERS)
    dispatch.add_argument("--size", required=True, choices=["S", "M", "L"])
    dispatch.add_argument("--brief", required=True, help="path to the task brief")
    dispatch.add_argument("--role", default="build", choices=["build", "review", "test"])
    dispatch.add_argument("--cloud", action="store_true")
    dispatch.add_argument("--final", action="store_true",
                          help="review the whole diff of a task built in increments, against the goal")
    dispatch.add_argument("--force", action="store_true", help="ignore the concurrent-worker cap")
    dispatch.add_argument("--fixes", type=host_id, metavar="PR",
                          help="the merged PR on this project that this task repairs; the ledger counts it as a follow-up")
    dispatch.add_argument("--fix-round", action="store_true",
                          help="resume the task's builder session with the PR's failed review or hands-on test, or with the "
                               "log of each check that failed on its head commit")
    dispatch.add_argument("--issue", type=host_id, metavar="N",
                          help="the issue the task is for, which its merge closes; needed in the night session")
    dispatch.add_argument("--scorecard", metavar="FILE",
                          help="why the night session may build it, as lines 1 to 5 such as `1. yes: <evidence>`: " +
                          "; ".join(night.QUESTIONS))

    work = add("work", cmd_work, "open an interactive session for a task in its own worktree")
    work.add_argument("--project", help="a registered project name, in place of <repo>")
    work.add_argument("repo", nargs="?")
    work.add_argument("task")

    rex_label = add("rex-label", cmd_rex_label,
                    "name this Rex tab after the task and its session after the project, if they have no label")
    rex_label.add_argument("--project", required=True, help="the project name; the session's label")
    rex_label.add_argument("--task", required=True, help="the task or goal slug; the tab's label")

    add("status", cmd_status, "list open tasks")
    add("fetch", cmd_fetch, "fetch origin for the current repository")

    estimate = add("estimate", cmd_estimate, "estimate a task from logged agent durations")
    add_repo_choice(estimate, required=True)
    estimate.add_argument("--tier", required=True, type=tier_argument, choices=gate.TIERS)
    estimate.add_argument("--size", required=True, choices=["S", "M", "L"])

    wait = add("wait", lambda args: (cmd_wait if args.merged is None else cmd_wait_merged)(args),
               "block until CI has answered on the PR a worker opened, or the worker ends; or, with --merged, until a "
               "separate goal's PR has merged or closed")
    wait.add_argument("task_id", nargs="?", help="the worker to wait for, as `suede dispatch` printed it")
    wait.add_argument("--merged", type=host_id, metavar="PR",
                      help="wait in place of a worker for this PR to merge or close, when your goal depends on it. Only "
                           "for the PR of a separate goal, never a way to merge one goal in parts")
    add_repo_choice(wait)
    wait.add_argument("--timeout", type=int, default=120, help="minutes")

    show = add("show", cmd_show, "print a PR's description and diff")
    show.add_argument("--pr", type=host_id)
    show.add_argument("--task")
    add_repo_choice(show)
    show.add_argument("--no-diff", action="store_true")
    show.add_argument("--final", action="store_true", help="the whole diff and earlier verdicts, for a final review")

    results = add("results", cmd_results, "print a PR's latest review, hands-on test result and CI state")
    results.add_argument("--pr", required=True, type=host_id)
    add_repo_choice(results)
    results.add_argument("--log", action="store_true", 
                         help="also print the end of the log: the step that failed of each failing check, and the "
                              "`Suede checks` step when it passed")

    issues = add("issues", cmd_issues, "print a repository's issues, read-only")
    issues.add_argument("number", nargs="?", type=host_id, help="print this issue in full, with its comments")
    add_repo_choice(issues)
    issues.add_argument("--all", action="store_true", help="include closed issues")
    issues.add_argument("--bodies", action="store_true", help="print every issue in full, with its comments")

    issue_create = add("issue-create", cmd_issue_create, "file one issue on a repository")
    add_repo_choice(issue_create)
    issue_create.add_argument("--title", required=True)
    issue_create.add_argument("--body-file", required=True, help="sent to the host exactly as written")
    issue_create.add_argument("--label", action="append", help="an existing label; give it once per label")
    issue_create.add_argument("--duplicate-ok", action="store_true",
                              help="file it even when an open issue has exactly this title")

    issue_close = add("issue-close", cmd_issue_close,
                      "close an open issue that a merged PR fixed, or that duplicates another issue")
    add_repo_choice(issue_close)
    issue_close.add_argument("--issue", required=True, type=host_id, metavar="N")
    evidence = issue_close.add_mutually_exclusive_group(required=True)
    evidence.add_argument("--fixed-by", type=host_id, metavar="PR", help="a PR merged in the same repository")
    evidence.add_argument("--duplicate-of", type=host_id, metavar="M", help="another issue in the same repository")

    tier = add("tier", cmd_tier, "lowest tier the changed files allow")
    tier.add_argument("--pr", type=host_id)
    add_repo_choice(tier)
    add("check", cmd_check, "fail if stub or hack markers were added or the scoped tests fail").add_argument("--base")
    body = add("check-body", cmd_check_body, "lint a PR description or comment")
    body.add_argument("file")
    body.add_argument("--comment", action="store_true")

    pr = add("pr", cmd_pr, "run the scoped tests, push the task branch, and open or update its PR")
    pr.add_argument("--title", help="a person may leave it out: it is then the title of the issue")
    pr.add_argument("--body-file", help="a person may leave it out: it is then made from the commits")
    pr.add_argument("--tier", type=tier_argument, choices=gate.TIERS)
    pr.add_argument("--draft", action="store_true",
                    help="open the PR as a draft, or turn it back into one, with no test run; without it the PR is "
                         "marked ready")

    verdict = add("verdict", cmd_verdict, "record a review verdict, or from a tester- worktree a hands-on test result")
    verdict.add_argument("result", choices=["pass", "fail", "blocked"])
    verdict.add_argument("--pr", required=True, type=host_id)
    verdict.add_argument("--body-file", required=True)
    verdict.add_argument("--repo")
    verdict.add_argument("--raise", dest="raised", action="store_true",
                         help="a reviewer's mark that the change is destructive or irreversible: the PR is R0 from now "
                              "on, never merges automatically, and needs a hands-on test")

    add_night_verbs(commands.add_parser("night", help="start, stop and report an unattended night"))

    sim.add_verbs(commands.add_parser(
        "sim", help="drive a throwaway iOS Simulator; the hands-on tester's only",
        formatter_class=lambda prog: argparse.HelpFormatter(prog, max_help_position=20, width=100)))

    update = add("update-branch", cmd_update_branch,
                 "merge the base branch into a task's branch and push, without a builder session")
    add_repo_choice(update, required=True)
    update.add_argument("--task", required=True)

    for name, handler, summary in (("merge", cmd_merge, "merge a PR after CI and review pass (asks the user)"),
                                   ("automerge", cmd_automerge,
                                    "merge an R2 PR, or an R1 PR in a switched-on repo, with no user involvement")):
        sub = add(name, handler, summary)
        sub.add_argument("--pr", required=True, type=host_id)
        add_repo_choice(sub)
        if handler is cmd_merge:
            sub.add_argument("--without-test", action="store_true",
                             help="merge an R0 PR whose hands-on test was blocked on the head commit")
            sub.add_argument("--without-review", action="store_true",
                             help="merge a PR that no worker built and nobody reviewed; for the person, at a terminal")
    drift = add("drift", cmd_drift, "print the commits automatic R1 merges brought in since the last drift check")
    add_repo_choice(drift, required=True)
    drift.add_argument("--checked", action="store_true", help="record that the drift review of those commits is done")
    add("ledger", cmd_ledger, "summarize prompts, denials, tokens, and estimates").add_argument("--days", type=int, default=14)
    add("install", installation.cmd_install, "install user settings, user memory, and the plugin from the locked copy")
    lock = add("lock", installation.cmd_lock, "replace the root-owned copy; a step of `update`, not for use by hand")
    lock.add_argument("--digest", help="of the package, as `update` showed it")
    setup = add("setup", installation.cmd_setup, "set Suede up on this Mac, and choose whether @home is backed up")
    whether = setup.add_mutually_exclusive_group()
    whether.add_argument("--backup", nargs="?", const="", metavar="NAME",
                         help="back up @home to a private GitHub repository, called %s unless you name it"
                              % backup.DEFAULT_NAME)
    whether.add_argument("--no-backup", action="store_true",
                         help="do not back it up, or stop doing so; nothing on GitHub is deleted")
    setup.add_argument("--sign-commits", action="store_true", help="have Claude's commits signed, as your git signs yours")
    setup.add_argument("--tangled", metavar="HANDLE",
                       help="sign Suede in to Tangled with an account of its own, in your browser")
    setup.add_argument("--key", metavar="PATH", help="the ssh key of that account; needed the first time")
    login = add("login", cmd_login, "sign you in to Tangled in your browser; once for each account you have there")
    login.add_argument("handle", help="the account's name on Tangled, such as ada.example")
    update = add("update", installation.cmd_update, "bring this machine to the npm package's version of Suede")
    update.add_argument("--allow-older", action="store_true", help="also when that version is older")
    add("doctor", cmd_doctor, "check the installation")
    add(rogue.COMMAND, None, "start one Claude session without Suede's rules; for the person, with their password")
    init = add("init", cmd_init, "add the Suede contract, CI, and git hooks to a project")
    init.add_argument("path", nargs="?", default=".")
    init.add_argument("--cloud", action="store_true", help="also vendor hooks for cloud sessions")
    init.add_argument("--keep-existing", action="store_true",
                      help="leave each git hook, workflow and pull request template that the project has")
    init.add_argument("--hooks-only", action="store_true",
                      help="only the git hooks, for a project that has the files, such as one from the template")
    move_files = add("move-files", moving.cmd_move_files, "a step of `suede move`: write Suede's files for Tangled")
    move_files.add_argument("folder")
    move_files.add_argument("--project", required=True, metavar="NAME")
    add("moved", moving.cmd_moved, "a step of `suede move`: set up a project that is on Tangled now") \
        .add_argument("folder")
    return parser


def refuse_when_sandboxed() -> None:
    """Every `suede` command is excluded from the sandbox only when it is the whole Bash command, so a state folder
    it cannot write means it was chained, piped or redirected into the sandbox."""
    try:
        os.makedirs(lib.STATE_DIR, exist_ok=True)
        tempfile.TemporaryFile(dir=lib.STATE_DIR).close()
    except OSError as error:
        fail("cannot write %s (%s): this `suede` is running inside the sandbox. Run it as its own Bash command, with "
             "nothing before it and no `;`, `&&`, `|` or `2>&1`." % (lib.STATE_DIR, error.strerror))


def main(argv: Optional[List[str]] = None) -> None:
    words = sys.argv[1:] if argv is None else argv
    if words[:1] == [rogue.ROOT_STEP]:
        rogue.write_pass(words[1:])
        return
    if words[:1] == [rogue.COMMAND] and words[1:] not in (["--help"], ["-h"]):  # the rest is for `claude`
        rogue.open_session(words[1:])
        return
    parser = build_parser()
    args = parser.parse_args(argv)
    rogue.refuse_inside(" ".join(filter(None, (args.command, getattr(args, "action", None)))))
    if args.command == "work" and bool(args.repo) == bool(args.project):
        parser.error("work takes <repo> <task> or --project <name> <task>")
    if args.command == "wait" and (bool(args.task_id) == (args.merged is not None)
                                   or args.task_id and named_repo(args)):
        parser.error("suede wait takes <task-id>, or --merged <pr> with --project <name> or --repo <path>")
    at_night = night.is_night_session(claude_session())
    if args.command in ("setup", "update", "lock") and not at_night:
        installation.refuse_in_a_claude_session(args.command)
    refuse_when_sandboxed()
    if not at_night:
        args.handler(args)
        return
    refuse_at_night(args)
    with night.one_at_a_time() if args.command in ("dispatch", "automerge") else contextlib.nullcontext():
        args.handler(args)
