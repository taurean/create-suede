"""suede: the one command for work that leaves the sandbox or touches GitHub."""
import argparse
import contextlib
import datetime
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, TextIO, Tuple

from . import attestation, checks, clock, gate, ledger, lib, lsp, night, session, sim, turn, verify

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
FINISHED = ("merged", "closed", "reviewed", "tested", "continued")
LOCK_ROOT = "/usr/local/suede"
LOCK_SOURCE = LOCK_ROOT + "/SOURCE"
PROJECTS_FILE = "projects.json"
MANAGED_SETTINGS = "/Library/Application Support/ClaudeCode/managed-settings.json"
USER_SETTINGS = os.path.join(lib.HOME, ".claude", "settings.json")
USER_MEMORY = os.path.join(lib.HOME, ".claude", "CLAUDE.md")
KNOWN_MARKETPLACES = os.path.join(lib.HOME, ".claude", "plugins", "known_marketplaces.json")
INSTALLED_PLUGINS = os.path.join(lib.HOME, ".claude", "plugins", "installed_plugins.json")
OFFICIAL_MARKETPLACE = os.path.join(lib.HOME, ".claude", "plugins", "marketplaces", lsp.OFFICIAL, ".claude-plugin",
                                    "marketplace.json")
PLUGIN_PARTS = ("scripts", "hooks", "agents", "skills")
MEMORY_BEGIN, MEMORY_END = "<!-- suede:begin -->", "<!-- suede:end -->"
LOCKED_DIRS = ["machine", "templates", "policy"]
COPIED_DIRS = ["plugin"] + LOCKED_DIRS
INIT_TEMPLATES = ("suede.json", "ci.yml", "suede-gate.yml", "pull_request_template.md", "pre-commit", "pre-push",
                  "cloud-settings.json")
SUEDE_HOME_MAIN = "main"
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
    "test": "You are the hands-on tester for task `%(task)s` (tier %(tier)s) in %(project)s, PR #%(pr)s. You have not "
            "seen the code, by design. Follow your agent instructions. The brief:\n\n%(brief)s",
}
START_SECONDS = 120
BACKGROUNDED = re.compile(r"^backgrounded · (\S+) ·", re.MULTILINE)
REX_TIMEOUT = "3s"
REX_RUN_SECONDS = 10
GATE_CONTEXT = "suede/gate"
GATE_WORKFLOW = "suede-gate"
GATE_WAITING = "Merge with `suede merge`; a merge from this page skips Suede's gate"
GATE_PASSED = "Suede's gate passed for this commit"
CLOSING_KEYWORD = r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#%d\b"
CLOSES_LINE = ("This task is GitHub issue #%d. End `## What` in the PR description with the line `Closes #%d`, so "
               "that the merge closes the issue.")
FIX_ROUND_LINE = ("Your PR failed its latest review or hands-on test. Fix what the verdict below found, commit, and "
                  "run `suede pr` to update the PR. The verdict, word for word:")

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_ROOT = os.path.dirname(SCRIPTS)
if os.path.basename(SOURCE_ROOT) == "plugin":
    SOURCE_ROOT = os.path.dirname(SOURCE_ROOT)


def fail(message: str) -> None:
    sys.exit("suede: " + message)


def must(cmd: List[str], cwd: Optional[str] = None) -> str:
    code, output = lib.run(cmd, cwd=cwd)
    if code != 0:
        fail("`%s` failed:\n%s" % (" ".join(cmd[:4]), lib.tail(output)))
    return output.strip()


def gh_json(args: List[str], cwd: Optional[str] = None):
    proc = subprocess.run(["gh"] + args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True)
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return None


def mark_gate(root: str, sha: str, state: str, description: str) -> None:
    """Sets the `suede/gate` commit status, which the PR page shows and the `suede-gate` workflow reads after a merge.

    GitHub keeps every status a commit was given; a later one only supersedes it.
    """
    must(["gh", "api", "-X", "POST", "repos/{owner}/{repo}/statuses/" + sha, "-f", "state=" + state,
          "-f", "context=" + GATE_CONTEXT, "-f", "description=" + description], cwd=root)


def read_text(path: str) -> str:
    with open(path) as handle:
        return handle.read()


def projects_file() -> str:
    """projects.json at the root of the suede-home checkout: the per-machine map from project name to main checkout."""
    if os.environ.get("SUEDE_PROJECTS"):
        return os.environ["SUEDE_PROJECTS"]
    checkout = home_checkout() or fail("cannot find the project registry: %s names no suede-home checkout; pass "
                                       "--repo <path>" % LOCK_SOURCE)
    return os.path.join(checkout, PROJECTS_FILE)


def home_checkout() -> Optional[str]:
    """The suede-home checkout: the one this code runs from, or the one the locked copy was made from."""
    return recorded_checkout() if SOURCE_ROOT == LOCK_ROOT else SOURCE_ROOT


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
    if tonight:
        refuse_night_dispatch(repo, args, tonight)
    register_project(repo)
    if args.role == "build":
        refuse_slug_of_another_role(args.task)
    if args.fix_round and (args.cloud or args.role != "build"):
        fail("--fix-round resumes a local builder session; it cannot be combined with %s"
             % ("--cloud" if args.cloud else "--role " + args.role))
    hosts = committed_allowed_hosts(repo)
    running = [value for value in load_tasks().values() if value.get("status") == "running"]
    if len(running) >= MAX_WORKERS and not args.force:
        fail("%d workers already running (%s); the cap is %d. Wait, or `suede close <task-id>` a dead one."
             % (len(running), ", ".join(v["task"] for v in running), MAX_WORKERS))
    project = lib.project_name(repo)
    findings = failed_verdict(repo, args.task) if args.fix_round else None
    worktree_path = os.path.join(repo, lib.WORKTREES_DIR, args.task)
    session, not_resumable = builder_session(project, args.task, worktree_path) if findings else (None, None)
    increment = continued_increment(repo, project, args) if args.role == "build" else None
    if args.role == "review" and not args.final:
        refuse_review_without_new_commits(repo, args.task)
    estimate = estimate_minutes(project, args.tier, args.size)
    task_id = "%s-%s-%d" % (project, args.task, int(time.time()))
    values = {"task": args.task, "tier": args.tier, "project": project, "brief": read_text(args.brief)}
    if args.role == "test":
        values["pr"] = pr_ready_for_test(repo, args)["number"]
    prompt = PROMPTS["final" if args.final else args.role] % values
    if args.role == "build" and args.issue:
        prompt += "\n\n" + CLOSES_LINE % (args.issue, args.issue)
    fix = FIX_ROUND_LINE + "\n\n" + findings if findings else None
    if fix:
        prompt += "\n\n" + fix
    model = MODELS[args.role][args.tier]
    if args.role in ("build", "review") and not args.cloud:
        for line in lsp.dispatch_warnings(lib.git(["ls-files", "-z"], repo)[1].split("\0"), OFFICIAL_MARKETPLACE,
                                          INSTALLED_PLUGINS, USER_SETTINGS):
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
        settings = {"env": {lib.WORKER_MARKER: "1"}}
        if hosts:
            settings["sandbox"] = {"network": {"allowedDomains": hosts}}
        flags += ["--settings", json.dumps(settings)]
        command = ["claude", "--bg", "--worktree", worktree, "-n", "%s · %s" % (project, worktree)] + flags + [prompt]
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
        record["fixes"] = args.fixes
    if args.fix_round:
        record["fix_round"] = True
    if args.issue:
        record["issue"] = args.issue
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
    issue = read_issue(args.issue, repo, NIGHT_ISSUE_FIELDS)
    blockers = night.scorecard_blockers(read_text(args.scorecard)) if args.scorecard else [
        "a night build needs `--scorecard <file>`"]
    blockers += night_project_blockers(repo, project, events)[args.tier]
    blockers += night.issue_blockers(issue, github_time(issue["createdAt"]), tonight, project, events)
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
        or gh_json(["pr", "view", "worktree-" + task, "--json", "number"], repo) is not None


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
    agents, trouble = listed_sessions(repo)
    if agents is None:
        return None, trouble
    found = [agent["sessionId"] for agent in agents if agent.get("id") == short.group(1)
             and str(agent.get("sessionId", "")).startswith(short.group(1))]
    if len(found) != 1:
        return None, "`claude agents --json` lists no session %s" % short.group(1)
    return found[0], ""


def listed_sessions(cwd: str, *flags: str) -> Tuple[Optional[List[dict]], str]:
    """What `claude agents --json` lists, or None and why it cannot be read."""
    code, listed = lib.run(["claude", "agents", "--json"] + list(flags), cwd=cwd, timeout=30)
    if code != 0:
        return None, "`claude agents --json` failed: %s" % (listed.strip().splitlines() or ["exit %d" % code])[0]
    try:
        agents = json.loads(listed)
    except ValueError:
        agents = None
    if not isinstance(agents, list):
        return None, "`claude agents --json` printed no JSON list"
    return [agent for agent in agents if isinstance(agent, dict)], ""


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


def failed_verdict(repo: str, task: str) -> str:
    """The newest review or hands-on test on the task's open PR, as `suede results` prints it; it must be a fail."""
    pr = gh_json(["pr", "view", "worktree-" + task, "--json", "url,state,comments"], repo)
    if not pr or pr["state"] != "OPEN":
        fail("worktree-%s has no open PR; --fix-round answers a failed review or hands-on test on one" % task)
    for body in reversed(comment_bodies(pr)):
        record = latest_record(gate.VERDICT_MARKER, [body]) or latest_record(gate.TEST_RESULT_MARKER, [body])
        if record:
            result, sha, text = record
            if result != "fail":
                fail("the latest verdict on %s is %s on %s; --fix-round answers a fail, so no session started"
                     % (pr["url"], result, sha[:8]))
            return text
    fail("%s has no review or hands-on test verdict; --fix-round answers a failed one, so no session started"
         % pr["url"])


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
    pr = gh_json(["pr", "view", branch, "--json", "number,url,state"], repo)
    if pr and pr["state"] == "MERGED" and os.path.isdir(worktree):
        fail("%s from `%s` is already merged and its worktree is still on that branch; pick a new slug"
             % (pr["url"], branch))
    if not pr or pr["state"] != "OPEN":
        return None
    if args.cloud:
        fail("%s already has an open PR (%s); its next increment runs locally, so dispatch it without --cloud"
             % (args.task, pr["url"]))
    restore_worktree(repo, branch, worktree)
    return max([value.get("increment", 1) for _key, value in earlier] or [1]) + 1


def restore_worktree(repo: str, branch: str, worktree: str) -> None:
    """Recreate a task's worktree from its pushed branch when it is gone."""
    if not os.path.isdir(worktree):
        must(["git", "fetch", "origin", branch], cwd=repo)
        must(["git", "worktree", "add", worktree, "-B", branch, "origin/" + branch], cwd=repo)


def start_worktree_from_origin(repo: str, branch: str, worktree: str) -> None:
    """Create a new task's worktree at the base branch as it is on origin, not as the local checkout last pulled it."""
    base = lib.protected_branches(lib.load_contract(repo))[0]
    code, output = lib.git(["fetch", "origin", base], repo, timeout=120)
    if code != 0:
        fail("could not fetch %s from origin, so no worker started: %s"
             % (base, (output.splitlines() or ["`git fetch` exited %d" % code])[0]))
    must(["git", "worktree", "add", worktree, "-b", branch, "origin/" + base], cwd=repo)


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
    pr = gh_json(["pr", "view", branch, "--json", "url,state,baseRefName"], repo)
    if not pr or pr["state"] != "OPEN":
        fail("%s has no open PR to update" % branch)
    base = "origin/" + pr["baseRefName"]
    worktree = os.path.join(repo, lib.WORKTREES_DIR, args.task)
    restore_worktree(repo, branch, worktree)
    if lib.current_branch(worktree) != branch:
        fail("%s is not on %s; nothing was merged or pushed" % (worktree, branch))
    changes = must(["git", "status", "--porcelain"], cwd=worktree)
    if changes:
        fail("%s has uncommitted changes; nothing was merged or pushed:\n%s" % (worktree, changes))
    must(["git", "fetch", "origin", branch, pr["baseRefName"]], cwd=worktree)
    local, remote = (must(["git", "rev-parse", ref], cwd=worktree) for ref in ("HEAD", "origin/" + branch))
    if local != remote:
        fail("%s in %s is at %s, which differs from origin's %s; nothing was merged or pushed. Dispatch the builder "
             "to push or reconcile it." % (branch, worktree, local[:8], remote[:8]))
    if is_ancestor(worktree, base, "HEAD"):
        print("%s already has %s; nothing to merge" % (branch, base))
        return
    code, output = lib.git(["merge", "--no-edit", base], worktree, timeout=120)
    if code != 0:
        conflicted = must(["git", "diff", "--name-only", "--diff-filter=U"], cwd=worktree)
        if not conflicted:
            fail("`git merge %s` failed in %s:\n%s" % (base, worktree, lib.tail(output)))
        must(["git", "merge", "--abort"], cwd=worktree)
        fail("merging %s into %s conflicts in %s; the merge was aborted and nothing was pushed. To take %s in, "
             "dispatch the builder to resolve it." % (base, branch, ", ".join(conflicted.split()), pr["baseRefName"]))
    must(["git", "push", "origin", branch], cwd=worktree)
    head = must(["git", "rev-parse", "HEAD"], cwd=worktree)
    mark_gate(worktree, head, "pending", GATE_WAITING)
    print("merged %s into %s as %s and pushed; CI runs on it next.\n%s" % (base, branch, head[:8], pr["url"]))


def is_ancestor(root: str, commit: str, descendant: str) -> bool:
    code, output = lib.git(["merge-base", "--is-ancestor", commit, descendant], root)
    if code not in (0, 1):
        fail("cannot tell whether %s is in %s:\n%s" % (commit, descendant, output))
    return code == 0


def refuse_review_without_new_commits(repo: str, task: str) -> None:
    pr = gh_json(["pr", "view", "worktree-" + task, "--json", SCOPE_FIELDS], repo)
    if not pr:
        return
    verdict = gate.latest_verdict(comment_bodies(pr))
    if verdict and verdict[1] == pr["headRefOid"]:
        result, reviewed = verdict
        fail("nothing was committed on worktree-%s since the %s verdict on %s; a review needs new commits"
             % (task, result, reviewed[:8]))


def pr_ready_for_test(repo: str, args) -> dict:
    if args.tier != gate.SENSITIVE:
        fail("a hands-on test is for %s tasks; %s was dispatched as %s" % (gate.SENSITIVE, args.task, args.tier))
    if args.cloud:
        fail("the hands-on test runs in a local tester- worktree; dispatch it without --cloud")
    pr = gh_json(["pr", "view", "worktree-" + args.task, "--json",
                  "number,url,state,headRefName,headRefOid,baseRefName,comments"], repo)
    if not pr or pr["state"] != "OPEN":
        fail("worktree-%s has no open PR to test" % args.task)
    review, _test = standing_results(repo, pr)
    if not gate.passed(review):
        fail("%s has no passing review for its head commit %s; the tester runs after the review passes"
             % (pr["url"], pr["headRefOid"][:8]))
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
    code, output = lib.run([rex, "--autostart=false", "--timeout=" + REX_TIMEOUT] + list(args), timeout=REX_RUN_SECONDS)
    if code == lib.TIMED_OUT:
        raise RexError("timed out")
    if code != 0 and "connecting to Rex server" in output:
        raise RexError("not running")
    if code != 0:
        first = (output.strip().splitlines() or ["exit %d" % code])[0]
        raise RexError("`rex %s` failed: %s" % (" ".join(args[:2]), first))
    return output


def rex_json(rex: str, *args: str) -> dict:
    output = run_rex(rex, *args)
    try:
        return json.loads(output)
    except ValueError:
        raise RexError("`rex %s` printed no JSON" % " ".join(args[:2]))


def reconcile_with_github() -> None:
    """Merges and closes done on GitHub directly never pass through `suede merge`, so ask GitHub."""
    states = {"MERGED": "merged", "CLOSED": "closed"}
    for key, value in load_tasks().items():
        if value.get("status") == "pr_open" and value.get("pr_url"):
            pr = gh_json(["pr", "view", value["pr_url"], "--json", "state"])
            if pr and pr.get("state") in states:
                update_task(key, status=states[pr["state"]])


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


def cmd_status(_args) -> None:
    reconcile_with_github()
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


def cmd_wait(args) -> None:
    deadline = time.time() + args.timeout * 60
    while time.time() < deadline:
        task = load_tasks().get(args.task_id) or fail("unknown task %s" % args.task_id)
        shown = shown_status(task)
        if shown != "running":
            print(("%s · %s is %s %s" % (task["project"], task["task"], shown, task.get("pr_url", ""))).rstrip())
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
        time.sleep(10)
    fail("%s is still running after %d minutes" % (args.task_id, args.timeout))


SCOPE_FIELDS = "number,url,title,state,isDraft,body,headRefName,headRefOid,baseRefName,comments"


def comment_bodies(pr: dict) -> List[str]:
    return [comment["body"] for comment in pr["comments"]]


def branch_line(root: str, pr: dict) -> List[gate.Step]:
    """The PR branch's own commits on its head's first-parent line, newest first, with what git says about each.

    The commit checked is `headRefOid`, the one `suede merge` passes to `--match-head-commit`.
    """
    base = "origin/" + pr["baseRefName"]
    must(["git", "fetch", "origin", pr["headRefName"], pr["baseRefName"]], cwd=root)
    line = []
    for row in must(["git", "rev-list", "--first-parent", "--parents", pr["headRefOid"], "^" + base],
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
    code, output = lib.git(["merge-tree", "--write-tree"] + parents, root)
    if code not in (0, 1):
        fail("`git merge-tree` of %s's parents failed:\n%s" % (merge[:8], output))
    return code == 0 and output.split()[0] == must(["git", "rev-parse", merge + "^{tree}"], cwd=root)


def standing_results(root: str, pr: dict) -> Tuple[Optional[gate.Standing], Optional[gate.Standing]]:
    """The review verdict and the hands-on test result that stand for the PR's head commit."""
    comments = comment_bodies(pr)
    return standings(root, pr, [gate.results(marker, comments) for marker in (gate.VERDICT_MARKER,
                                                                             gate.TEST_RESULT_MARKER)])


def standings(root: str, pr: dict, records: List[List[Tuple[str, str]]]) -> Tuple[Optional[gate.Standing], ...]:
    """For each list of recorded (result, sha) pairs, the latest one when it stands for the PR's head commit.

    Only an open PR's results carry over merges, and only then is its branch walked: `suede merge` deletes a
    merged PR's branch.
    """
    head = pr["headRefOid"]
    off_head = any(found[-1][1] != head for found in records if found)
    line = branch_line(root, pr) if pr["state"] == "OPEN" and off_head else []
    return tuple(gate.standing(found, head, line) for found in records)


def carried_note(label: str, standing: gate.Standing, head: str, base: str) -> str:
    return "%s: %s on %s, carried to head %s over %s from %s" % (
        label, standing.result, standing.sha[:8], head[:8], counted_noun(standing.merges, "clean merge"), base)


def review_scope(root: str, pr: dict) -> Tuple[str, Optional[List[str]], List[str]]:
    """The scope line, the commits since the latest verdict (None when the whole diff is in scope), and the
    merge commits since it.

    The verdict comments are the record of what was reviewed. Commits that came in by merging the base
    branch were reviewed there, so they are left out; only what each merge commit itself changed is in scope.
    """
    verdict = gate.latest_verdict(comment_bodies(pr))
    if not verdict:
        return "Scope: whole diff; no verdict yet.", None, []
    result, reviewed = verdict
    must(["git", "fetch", "origin", pr["headRefName"], pr["baseRefName"]], cwd=root)
    if lib.git(["merge-base", "--is-ancestor", reviewed, pr["headRefOid"]], root)[0] != 0:
        return ("Scope: whole diff; %s, which the %s verdict reviewed, is no longer on the branch (rebased or "
                "force-pushed)." % (reviewed[:8], result)), None, []
    since = ["git", "rev-list", "--reverse", pr["headRefOid"], "^" + reviewed, "^origin/" + pr["baseRefName"]]
    commits = must(since + ["--no-merges"], cwd=root).split()
    merges = must(since + ["--merges"], cwd=root).split()
    counted = [counted_noun(len(commits), "commit")] if commits or not merges else []
    if merges:
        counted.append(counted_noun(len(merges), "merge"))
    return ("Scope: %s%s since the %s verdict on %s; commits merged in from %s are left out."
            % ("" if commits else "only ", " and ".join(counted), result, reviewed[:8], pr["baseRefName"])), \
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
    target = str(args.pr) if args.pr else "worktree-" + args.task
    pr = gh_json(["pr", "view", target, "--json", SCOPE_FIELDS], root) or fail("no PR found for %s" % target)
    commits, merges = None, []
    if args.final:
        print("Scope: whole diff; final review.\n")
    elif not args.no_diff:
        line, commits, merges = review_scope(root, pr)
        print(line + "\n")
    print("#%s %s [%s%s]\n%s\n\n%s\n" % (pr["number"], pr["title"], pr["state"], ", draft" if pr["isDraft"] else "",
                                          pr["url"], pr["body"]))
    if args.final:
        verdicts = [body.strip() for body in comment_bodies(pr) if gate.VERDICT_MARKER.search(body)]
        print("Earlier verdicts:\n\n%s\n" % "\n\n".join(verdicts or ["none"]))
    if args.no_diff:
        return
    if commits is None:
        print(must(["gh", "pr", "diff", str(pr["number"])], cwd=root))
    elif commits:
        print(must(["git", "show", "--stat", "--patch"] + commits, cwd=root))
    for merge in merges:
        print(merge_note(root, merge))


def cmd_close(args) -> None:
    update_task(args.task_id, status="closed")


def cmd_fetch(_args) -> None:
    print(must(["git", "fetch", "--prune", "origin"], cwd=repo_here()) or "fetched")


def cmd_tier(args) -> None:
    root = repo_here(args)
    contract = lib.load_contract(lib.main_checkout(root))
    if args.pr:
        data = gh_json(["pr", "view", str(args.pr), "--json", "files"], root) or fail("cannot read PR %s" % args.pr)
        files = [entry["path"] for entry in data["files"]]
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
    must(["git", "push", "-u", "origin", "HEAD"], cwd=root)
    if content:
        with lib.changed_state(lib.root_key(root)) as state:
            state["pushed"] = content


def with_closing_keyword(body: str, issue: int) -> str:
    """The body with `Closes #<issue>` as the last line of `## What`, unless that section already closes the issue."""
    if re.search(CLOSING_KEYWORD % issue, checks.pr_sections(body).get("What", ""), re.IGNORECASE):
        return body
    lines = body.split("\n")
    start = next((index for index, line in enumerate(lines) if line.strip() == "## What"), None)
    if start is None:
        return body
    end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    lines.insert(end, "Closes #%d" % issue)
    return "\n".join(lines)


def cmd_pr(args) -> None:
    root = repo_here()
    contract = lib.load_contract(lib.main_checkout(root))
    branch = lib.current_branch(root)
    protected = lib.protected_branches(contract)
    if not branch or branch in protected:
        fail("open PRs from a task branch, not from `%s`" % (branch or "a detached HEAD"))
    project, task = lib.project_name(root), lib.task_name(root)
    body = read_text(args.body_file)
    issue = next((record["issue"] for _, record in build_records(project, task) if record.get("issue")), None)
    if issue:
        body = with_closing_keyword(body, issue)
    problems = checks.lint_pr_body(body)
    if problems:
        fail("PR description does not meet the format:\n  " + "\n  ".join(problems))
    task_id = lib.find_task(project, task)
    base = lib.base_ref(root, contract)
    if lib.git(["rev-list", "--count", base + "..HEAD"], root)[1] == "0":
        if not args.draft:
            fail("nothing to review: `%s` has no commits ahead of %s" % (branch, base))
        must(["git", "commit", "--allow-empty", "-m", "Stop: %s" % task], cwd=root)
    if not args.draft:
        test_before_push(root)
    declared = args.tier or gate.current_tier((load_tasks().get(task_id) or {}).get("tier"))
    floor = gate.tier_floor(lib.changed_files(root, base), contract)
    tier = gate.effective_tier(declared, floor)
    body = "%s\n\n<!-- suede: tier=%s task=%s -->\n" % (body.rstrip(), tier, task)
    push_branch(root)
    head = must(["git", "rev-parse", "HEAD"], cwd=root)
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as handle:
        handle.write(body)
    existing = gh_json(["pr", "view", "--json", "number,url,isDraft"], root)
    if existing:
        must(["gh", "pr", "edit", str(existing["number"]), "--title", args.title, "--body-file", handle.name], cwd=root)
        if existing["isDraft"] != args.draft:
            must(["gh", "pr", "ready", str(existing["number"])] + (["--undo"] if args.draft else []), cwd=root)
        url = existing["url"]
    else:
        must(["gh", "pr", "create", "--title", args.title, "--body-file", handle.name,
              "--base", protected[0], "--head", branch] + (["--draft"] if args.draft else []), cwd=root)
        url = (gh_json(["pr", "view", "--json", "url"], root) or fail("the PR was not created"))["url"]
    os.unlink(handle.name)
    mark_gate(root, head, "pending", GATE_WAITING)
    update_task(task_id, status="pr_open", pr_url=url, pr_opened=int(time.time()), tier=tier, draft=args.draft)
    lib.log_event("pr_opened", task_id=task_id, project=project, task=task, tier=tier, url=url, draft=args.draft)
    print("%s%s\ntier: %s%s" % (url, " (draft)" if args.draft else "", tier,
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
    pr = gh_json(["pr", "view", str(args.pr), "--json", "headRefOid,headRefName,url"], root) or fail("cannot read PR %s" % args.pr)
    task = pr_task(pr)
    if session != lib.WORKTREE_PREFIXES[role] + task:
        fail("PR #%s is task `%s`; this session is %s, so it cannot record the PR's %s"
             % (args.pr, task, session, "hands-on test" if tester else "review"))
    text_hash = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    elsewhere = ledger.verdict_with_text(ledger.read_events(), text_hash, pr["url"])
    if elsewhere:
        fail("this text is already recorded as a verdict on PR #%s (%s); write PR #%s's verdict fresh, about its "
             "own diff" % (ledger.PR_URL.fullmatch(elsewhere).group(1), elsewhere, args.pr))
    try:
        attested = attestation.use(task_id, load_tasks()[task_id].get("session"), args.pr, args.result, args.raised,
                                   attestation.digest(body))
    except (LookupError, OSError) as missing:
        fail("nothing posted or logged: %s. The guard issues one attestation, good for %d seconds and one use, when "
             "the session `suede dispatch` bound to %s runs a plain `/usr/local/suede/bin/suede verdict` from it "
             "with this PR, result, --raise and body file" % (missing, attestation.FRESH_SECONDS, session))
    marker = gate.TEST_MARKER if tester else gate.REVIEW_MARKER
    markers = marker % (args.result, pr["headRefOid"]) + ("\n" + gate.RAISE_MARKER if args.raised else "")
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as handle:
        handle.write("%s\n%s\n" % (markers, text.strip()))
    must(["gh", "pr", "comment", str(args.pr), "--body-file", handle.name], cwd=root)
    os.unlink(handle.name)
    update_task(task_id, status="tested" if tester else "reviewed", verdict=args.result)
    visible = checks.visible_lines(text)
    findings = sum(1 for line in visible if NUMBERED_LINE.match(line))
    lib.log_event(role + "_verdict", result=args.result, url=pr["url"], project=project, task=task, findings=findings,
                  notes=count_notes(visible), sha=pr["headRefOid"], raised=None if tester else args.raised,
                  text_hash=text_hash, attestation=attested["id"], session=attested["session"])
    print("recorded %s%s for %s" % ("hands-on test " if tester else "", args.result, pr["headRefOid"][:8]))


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


def pr_task(pr: dict) -> str:
    branch = pr["headRefName"]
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


def ci_checks(pr: int, root: str) -> List[dict]:
    """The PR's CI checks, each with `name`, `bucket` and `link`; empty both when none ran and when `gh` failed.

    `gh pr checks` lists every status and workflow job on the head commit, so it lists the gate's own two as well,
    which are not CI: the `suede/gate` status, whose pending state would hold every merge, and the `suede-gate`
    workflow's job, which fails on a PR merged outside the gate whether or not its CI passed.
    """
    rows = gh_json(["pr", "checks", str(pr), "--json", "name,bucket,link,workflow,startedAt,completedAt"], root) or []
    return [row for row in rows if row["name"] != GATE_CONTEXT and row["workflow"] != GATE_WORKFLOW]


def ci_interval(check_rows: List[dict]) -> Optional[clock.Interval]:
    """From the first start to the last finish of the checks, or None while one is pending or when none ran.

    `gh` gives a check that never ran, such as a skipped job, the year 1 for a time."""
    ran = [(row["startedAt"], row["completedAt"]) for row in check_rows
           if not (row["startedAt"].startswith(NEVER_STARTED) or row["completedAt"].startswith(NEVER_STARTED))]
    if not ran or any(row["bucket"] == "pending" for row in check_rows):
        return None
    first, last = min(started for started, _ in ran), max(completed for _, completed in ran)
    return github_time(first), github_time(last)


def github_time(text: str) -> int:
    return int(datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


NEVER_STARTED = "0001-"
LOG_TAIL_LINES = 80
ACTIONS_JOB = re.compile(r"/actions/runs/\d+/job/(\d+)")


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


def failed_step_log(check: dict, root: str) -> str:
    job = ACTIONS_JOB.search(check.get("link") or "")
    if not job:
        return "cannot read the log: %s is not a GitHub Actions job" % check.get("link")
    code, output = lib.run(["gh", "run", "view", "--job", job.group(1), "--log-failed"], cwd=root)
    if code != 0:
        return "cannot read the log: " + output.strip().rsplit("\n", 1)[-1]
    return "\n".join(output.splitlines()[-LOG_TAIL_LINES:])


def cmd_results(args) -> None:
    session = lib.task_name(os.getcwd())
    if session.startswith(lib.WORKTREE_PREFIXES["test"]):
        fail("`suede results` shows reviews and CI, which a tester must not see; this session is in the %s worktree"
             % session)
    reviewer = session.startswith(lib.WORKTREE_PREFIXES["review"])
    root = repo_here(args)
    pr = gh_json(["pr", "view", str(args.pr), "--json",
                  "number,url,title,state,isDraft,body,headRefName,headRefOid,baseRefName,comments"],
                 root) or fail("no PR found for %s" % args.pr)
    head, base, comments = pr["headRefOid"], pr["baseRefName"], comment_bodies(pr)
    review, test = standing_results(root, pr)
    checks_run = ci_checks(args.pr, root)
    print("#%s %s [%s%s]\n%s\nhead %s\n" % (pr["number"], pr["title"], pr["state"],
                                           ", draft" if pr["isDraft"] else "", pr["url"], head[:8]))
    if pr["state"] == "MERGED" and not merged_through_gate(root, pr):
        print(outside_gate_line(pr, review, test, checks_run) + "\n")
    print(shown_record("Review", latest_record(gate.VERDICT_MARKER, comments), review, head, base) + "\n")
    if not reviewer:
        print(shown_record("Hands-on test", latest_record(gate.TEST_RESULT_MARKER, comments), test, head, base) + "\n")
    print(ledger.time_line(ledger.read_events(), pr["url"], ci_interval(checks_run)) + "\n")
    if not checks_run:
        print("CI: no checks reported")
        return
    print("CI: " + ci_summary([row["bucket"] for row in checks_run]))
    for row in checks_run:
        print("  %-8s %s" % (row["bucket"], row["name"]))
    if args.log:
        for row in checks_run:
            if failing(row["bucket"]):
                print("\nLog: %s\n%s" % (row["name"], failed_step_log(row, root)))


def merged_through_gate(root: str, pr: dict) -> bool:
    """Whether `suede merge` merged the PR: its head's `suede/gate` status is success, or, for a PR merged before
    Suede set that status, the ledger recorded the merge."""
    combined = gh_json(["api", "repos/{owner}/{repo}/commits/%s/status" % pr["headRefOid"]], root) \
        or fail("cannot read the commit statuses of %s" % pr["headRefOid"][:8])
    if any(status["context"] == GATE_CONTEXT and status["state"] == "success" for status in combined["statuses"]):
        return True
    return any(event["event"] == "merged" and event["url"] == pr["url"] for event in ledger.read_events())


def outside_gate_line(pr: dict, review: Optional[gate.Standing], test: Optional[gate.Standing],
                      checks_run: List[dict]) -> str:
    """Which of the gate's checks the merged head lacked; the hands-on test counts only for an R0 PR."""
    sensitive = gate.declared_tier(pr["body"]) == gate.SENSITIVE or gate.raised_in(comment_bodies(pr))
    parts = [("review", gate.passed(review)),
             ("CI", bool(checks_run) and ci_summary([row["bucket"] for row in checks_run]) == "passing")]
    if sensitive:
        parts.insert(1, ("hands-on test", gate.passed(test)))
    missing = [name for name, ok in parts if not ok]
    line = "Merged outside the Suede gate: head %s has no %s success; " % (pr["headRefOid"][:8], GATE_CONTEXT)
    if missing:
        return line + "missing on that commit: " + ", ".join(missing)
    names = [name for name, _ in parts]
    return line + "%s and %s had passed on that commit" % (", ".join(names[:-1]), names[-1])


ISSUE_FIELDS = "number,title,state,labels,milestone"
FULL_ISSUE_FIELDS = ISSUE_FIELDS + ",url,body,comments"
NIGHT_ISSUE_FIELDS = FULL_ISSUE_FIELDS + ",author,createdAt"
EVERY_ISSUE = "100000"
TREE_ID = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")
GH_NOT_A_REASON = re.compile(r"^(\w+ )?warning:|^A new release of gh is available:|^To upgrade, run:"
                             r"|^https://github\.com/cli/cli/releases/", re.IGNORECASE)


def gh_output(args: List[str], root: str, subject: str) -> str:
    """`gh`'s output; on failure, exit naming the subject and the first line of `gh`'s reason that is not a warning
    or gh's update notice, either of which gh can print before the error."""
    proc = subprocess.run(["gh"] + args, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True)
    if proc.returncode != 0:
        lines = [line.strip() for line in proc.stderr.splitlines() if line.strip()]
        reasons = [line for line in lines if not GH_NOT_A_REASON.match(line)] or lines
        fail("%s: %s" % (subject, reasons[0] if reasons else
                         "gh exited with status %d and gave no reason" % proc.returncode))
    return proc.stdout


def gh_read(args: List[str], root: str, subject: str):
    return json.loads(gh_output(args, root, subject))


def issue_labels(issue: dict) -> str:
    return ", ".join(label["name"] for label in issue["labels"]) or "none"


def issue_milestone(issue: dict) -> str:
    return (issue["milestone"] or {}).get("title") or "none"


def issue_line(issue: dict, with_state: bool) -> str:
    state = issue["state"] + " " if with_state else ""
    return "#%s %s%s | labels: %s | milestone: %s" % (issue["number"], state, issue["title"], issue_labels(issue),
                                                      issue_milestone(issue))


def issue_in_full(issue: dict) -> str:
    parts = ["#%s %s\nState: %s\nLabels: %s\nMilestone: %s\nURL: %s" % (
        issue["number"], issue["title"], issue["state"], issue_labels(issue), issue_milestone(issue), issue["url"]),
        issue["body"].rstrip("\n") or "No description."]
    parts += ["Comment by %s on %s:\n%s" % (comment["author"]["login"], comment["createdAt"],
                                             comment["body"].rstrip("\n"))
              for comment in issue["comments"]] or ["No comments."]
    return "\n\n".join(parts)


def read_issue(number: int, root: str, fields: str) -> dict:
    issue = gh_read(["issue", "view", str(number), "--json", fields], root, "issue #%d" % number)
    if "/pull/" in issue["url"]:
        fail("#%d is a pull request, not an issue" % number)
    return issue


def cmd_issues(args) -> None:
    root = repo_here(args)
    at_night = night.is_night_session(claude_session())
    if args.number is not None:
        if args.all or args.bodies:
            fail("give either an issue number or --all/--bodies, not both")
        issue = read_issue(args.number, root, NIGHT_ISSUE_FIELDS if at_night else FULL_ISSUE_FIELDS)
        if at_night and not night.owner_wrote_all(issue):
            fail("issue #%d is hidden from the night session: it has a body or comment by someone other than the repo "
                 "owner" % args.number)
        print(issue_in_full(issue))
        return
    fields = NIGHT_ISSUE_FIELDS if at_night else FULL_ISSUE_FIELDS if args.bodies else ISSUE_FIELDS
    found = gh_read(["issue", "list", "--state", "all" if args.all else "open", "--limit", EVERY_ISSUE,
                     "--json", fields], root, "issues")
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
        open_issues = gh_read(["issue", "list", "--state", "open", "--limit", EVERY_ISSUE, "--json", "number,title,url"],
                              root, "issue not created")
        for existing in open_issues:
            if existing["title"] == args.title:
                fail("an open issue already has this title: #%s %s; nothing was created (--duplicate-ok files it "
                     "anyway)" % (existing["number"], existing["url"]))
    labels = [arg for name in args.label or [] for arg in ("--label", name)]
    url = gh_output(["issue", "create", "--title", args.title, "--body-file", body_file] + labels, root,
                    "issue not created").strip()
    print("#%s %s" % (url.rsplit("/", 1)[-1], url))


def cmd_issue_close(args) -> None:
    refuse_in_worker("issue-close")
    root = repo_here(args)
    if args.duplicate_of == args.issue:
        fail("issue #%d cannot be a duplicate of itself; nothing changed" % args.issue)
    subject = "issue #%d not closed" % args.issue
    issue = read_issue(args.issue, root, "number,state,url")
    if issue["state"] != "OPEN":
        fail("issue #%d is already closed; nothing changed" % args.issue)
    if args.fixed_by:
        found = gh_read(["issue", "view", str(args.fixed_by), "--json", "url"], root, subject)
        if "/pull/" not in found["url"]:
            fail("#%d is an issue, not a pull request; issue #%d stays open" % (args.fixed_by, args.issue))
        pr = gh_read(["pr", "view", str(args.fixed_by), "--json", "state"], root, subject)
        if pr["state"] != "MERGED":
            fail("PR #%d is %s, not merged; issue #%d stays open"
                 % (args.fixed_by, "open" if pr["state"] == "OPEN" else "closed without merging", args.issue))
        how = ["--reason", "completed", "--comment", "Fixed by #%d." % args.fixed_by]
        said = "as completed, fixed by #%d" % args.fixed_by
    else:
        read_issue(args.duplicate_of, root, "url")
        how = ["--duplicate-of", str(args.duplicate_of), "--comment", "Duplicate of #%d." % args.duplicate_of]
        said = "as a duplicate of #%d" % args.duplicate_of
    gh_output(["issue", "close", str(args.issue)] + how, root, subject)
    print("closed #%d %s: %s" % (args.issue, said, issue["url"]))


def merge(args, automatic: bool) -> None:
    refuse_in_worker("automerge" if automatic else "merge")
    tonight = night_here()
    root = repo_here(args)
    contract = lib.load_contract(lib.main_checkout(root))
    fields = "number,state,isDraft,body,baseRefName,headRefName,headRefOid,files,comments,url"
    pr = gh_json(["pr", "view", str(args.pr), "--json", fields], root) or fail("cannot read PR %s" % args.pr)
    check_rows = ci_checks(args.pr, root)
    files = [entry["path"] for entry in pr["files"]]
    project, comments, events = lib.project_name(root), comment_bodies(pr), ledger.read_events()
    review, test, posted_review, posted_test = standings(root, pr, [
        ledger.attested_results(events, "review_verdict", pr["url"]),
        ledger.attested_results(events, "test_verdict", pr["url"]),
        gate.results(gate.VERDICT_MARKER, comments), gate.results(gate.TEST_RESULT_MARKER, comments)])
    recorded = gate.Recorded(pr_task(pr), ledger.dispatched_tier(events, project, pr_task(pr)),
                             ledger.raised(events, pr["url"]) or gate.raised_in(comments))
    tier = gate.merge_tier(files, contract, pr["body"], recorded)
    blockers = gate.merge_blockers(pr, [row["bucket"] for row in check_rows], review, posted_review)
    if pr["state"] == "OPEN":
        blockers += base_blockers(root, pr, tier)
    base_sha = None
    if automatic:
        base_sha = fetched(root, pr["baseRefName"])
        held = standard_hold(root, contract, project, pr["baseRefName"], events)
        blockers += gate.automerge_blockers(pr, files, contract, recorded, held)
        if tonight:
            blockers += night_merge_blockers(root, contract, pr, tonight)
    else:
        blockers += gate.hands_on_blockers(tier, test, args.without_test, posted_test)
    carried = "".join("\n" + carried_note(label, standing, pr["headRefOid"], pr["baseRefName"])
                      for label, standing in (("Review", review), ("Hands-on test", None if automatic else test))
                      if standing and standing.merges)
    if blockers:
        if tonight:
            lib.log_event("night_merge_refused", night=tonight["id"], url=pr["url"], blockers=blockers)
        fail("not merged: %s\n  - %s%s" % (pr["url"], "\n  - ".join(blockers), carried))
    mark_gate(root, pr["headRefOid"], "success", GATE_PASSED)
    must(["gh", "pr", "merge", str(args.pr), "--squash", "--match-head-commit", pr["headRefOid"]], cwd=root)
    lib.run(["gh", "api", "-X", "DELETE", "repos/{owner}/{repo}/git/refs/heads/" + pr["headRefName"]], cwd=root)
    for key, value in load_tasks().items():
        if value.get("pr_url") == pr["url"]:
            update_task(key, status="merged", merged=int(time.time()))
    ci = ci_interval(check_rows)
    lib.log_event("merged", url=pr["url"], project=project, tier=tier, automatic=automatic, base_sha=base_sha,
                  night=tonight and tonight["id"], ci_started=ci and ci[0], ci_seconds=ci and ci[1] - ci[0])
    how = "automatically, " + tier if automatic else "on your say-so"
    if not automatic and args.without_test:
        how += ", without a hands-on test"
    print("merged %s (%s)%s" % (pr["url"], how, carried))
    if automatic and tier == gate.STANDARD:
        print("revert: " + revert_command(root, pr))
        print(drift_line(root, project, pr["baseRefName"]))
    checkout = lib.main_checkout(root)
    locked_from = recorded_checkout()
    if locked_from and os.path.realpath(checkout) == os.path.realpath(locked_from):
        for line in pull_and_report(checkout):
            print(line)
    else:
        print(pull_project(checkout, pr["baseRefName"]))


def night_merge_blockers(root: str, contract: Optional[dict], pr: dict, tonight: dict) -> List[str]:
    blockers = night.automerge_blockers(tonight, pr["url"], ledger.read_events(), int(time.time()))
    if contract != contract_on_origin(root, pr["baseRefName"]):
        blockers.append("suede.json in the checkout differs from origin's %s, and the gate read the checkout's"
                        % pr["baseRefName"])
    return blockers


def base_blockers(root: str, pr: dict, tier: str) -> List[str]:
    """What the PR's base, as origin has it now, holds against merging the PR's head commit."""
    base, head = pr["baseRefName"], pr["headRefOid"]
    must(["git", "fetch", "origin", pr["headRefName"], base], cwd=root)
    red = red_runs_on(root, base, "not merged")
    behind_by = api_field("compare/%s...%s" % (base, head), "behind_by", root,
                          "not merged: cannot compare the branch with %s" % base)
    return gate.base_blockers(base, tier, behind_by, red, conflicted_files(root, base, head))


def red_runs_on(root: str, base: str, refusal: str) -> List[str]:
    """The URLs of the runs that make CI red on origin's `base`, which is already fetched. `refusal` says what does
    not happen when GitHub cannot say."""
    runs = api_field("actions/runs?branch=%s&event=push&per_page=100" % base, "workflow_runs", root,
                     "%s: cannot read CI runs on %s" % (refusal, base))
    workflows = must(["git", "-c", "core.quotePath=false", "ls-tree", "-r", "--full-tree", "--name-only",
                      "origin/" + base, ".github/workflows"], cwd=root).splitlines()
    return gate.red_runs(runs, workflows)


def api_field(path: str, field: str, root: str, subject: str):
    """One field of what GitHub's API answers about the repository. An answer without it is an error body, which must
    not pass for a green base or a branch that is 0 behind."""
    answer = gh_read(["api", "repos/{owner}/{repo}/" + path], root, subject)
    if field not in answer:
        fail("%s: GitHub's answer has no `%s`: %s" % (subject, field, answer.get("message")))
    return answer[field]


def conflicted_files(root: str, base: str, head: str) -> List[str]:
    """The files git cannot merge between origin's `base` and `head`.

    `git merge-tree` exits 1 for a conflict and for a commit it cannot read; only a conflict prints a tree id first.
    """
    code, output = lib.git(["merge-tree", "--write-tree", "--name-only", "--no-messages", "origin/" + base, head], root)
    if code == 0:
        return []
    tree, *files = output.splitlines() or [""]
    if code != 1 or not TREE_ID.match(tree):
        fail("not merged: cannot tell whether %s conflicts with %s:\n%s" % (head[:8], base, lib.tail(output)))
    return files


def pull_project(checkout: str, base: str) -> str:
    """Fast-forwards a project's main checkout to origin's `base`, leaving the owner's uncommitted changes to
    git's own refusal to overwrite them. Says what happened, and when it did not pull, the command to run."""
    branch = lib.current_branch(checkout)
    if branch != base:
        return "not pulled: %s is on %s, not %s\n  run: git -C %s switch %s && git -C %s pull --ff-only" % (
            checkout, branch or "a detached HEAD", base, checkout, base, checkout)
    code, output = lib.git(["fetch", "origin", base], checkout, timeout=120)
    if code != 0:
        return "not pulled: `git fetch origin %s` failed:\n%s" % (base, lib.tail(output))
    code, _ = lib.git(["merge-base", "--is-ancestor", "HEAD", "origin/" + base], checkout)
    if code != 0:
        return "not pulled: %s has diverged from origin/%s\n  run: git -C %s pull --rebase" % (checkout, base,
                                                                                               checkout)
    code, output = lib.git(["merge", "--ff-only", "origin/" + base], checkout, timeout=120)
    if code != 0:
        overwritten = local_changes_in_the_way(output)
        if overwritten:
            return ("not pulled: %s has local changes that the merge would overwrite: %s\n"
                    "  run: git -C %s stash && git -C %s pull --ff-only && git -C %s stash pop"
                    % (checkout, ", ".join(overwritten), checkout, checkout, checkout))
        return "not pulled: `git merge --ff-only origin/%s` failed:\n%s" % (base, lib.tail(output))
    _code, head = lib.git(["rev-parse", "--short=7", "HEAD"], checkout)
    return "pulled %s to %s" % (checkout, head)


def local_changes_in_the_way(output: str) -> List[str]:
    """The files git names when it refuses a merge because uncommitted changes to them would be overwritten."""
    named, listing = [], False
    for line in output.splitlines():
        if "Your local changes to the following files would be overwritten" in line:
            listing = True
        elif listing and line.startswith("\t"):
            named.append(line.strip())
        elif listing:
            break
    return named


def fetched(root: str, branch: str) -> str:
    """Fetches `branch` from origin; returns the commit origin has it at."""
    must(["git", "fetch", "origin", branch], cwd=root)
    return must(["git", "rev-parse", "origin/" + branch], cwd=root)


def standard_hold(root: str, contract: dict, project: str, base: str, events: List[dict]) -> Optional[str]:
    """Why R1 does not merge automatically today in a switched-on repo, read from `base` as origin has it."""
    start = gate.switch_date(contract)
    if start is None:
        return None
    subjects = must(["git", "log", "--format=%s", "origin/" + base], cwd=root).splitlines()
    merges = [(ledger.pr_number(event["url"]), datetime.date.fromtimestamp(event["ts"]))
              for event in ledger.automatic_standard_merges(events, project)]
    return gate.standard_hold(start, datetime.date.today(), merges, ledger.reverted_prs(subjects),
                              ledger.fix_tasks(events, project))


def revert_command(root: str, pr: dict) -> str:
    """The commands that open a PR reverting a squash-merged PR; its commit subject names the PR it reverts, which
    is what suspends R1 automerge once the revert merges."""
    view = gh_json(["pr", "view", str(pr["number"]), "--json", "mergeCommit"], root) or \
        fail("merged %s, but cannot read its merge commit to print the revert" % pr["url"])
    branch, base = "revert-%d" % pr["number"], pr["baseRefName"]
    return ("git fetch origin %s && git switch -c %s origin/%s && git revert --no-edit %s && git push -u origin %s && "
            "gh pr create --fill && git switch -"
            % (base, branch, base, view["mergeCommit"]["oid"], branch))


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
    projects = projects_for_the_night()
    if last and not night.is_over(last, now):
        print("the keeper of the night that began at %s was killed; ending that night first"
              % night.shown_time(last["started"]))
        night.stop(now)
        with night.one_at_a_time():
            stop_night_session(last)
        write_night_report(night.settled())
    tonight = night.begin(night.next_at(args.until, now), args.max_merges, projects, now)
    lib.log_event("night_started", night=tonight["id"], deadline=tonight["deadline"], max_merges=args.max_merges)
    start_keeper(tonight, place)
    with night.one_at_a_time():
        trouble = start_night_session(tonight, "the night began")
    print("the night is on until %s, with at most %s, in %s"
          % (night.shown_time(tonight["deadline"]), counted_noun(tonight["max_merges"], "merge"), ", ".join(projects)))
    if trouble:
        print("no session started yet: %s\nThe keeper tries again every %d minutes."
              % (trouble, night.RETRY_SECONDS // 60))


def projects_for_the_night() -> List[str]:
    """The registered projects that the night may build in; fails when there is none, with what each one lacks."""
    qualified, lacking, events = [], [], ledger.read_events()
    for name in sorted(read_projects()):
        try:
            blockers = night_project_blockers(project_repo(name), name, events)
        except SystemExit as unreadable:  # one project that cannot be read does not hold up the others
            lacking.append("%s: %s" % (name, unreadable))
            continue
        if blockers[gate.ROUTINE]:
            lacking.append("%s:\n    - %s" % (name, "\n    - ".join(blockers[gate.STANDARD])))
        else:
            qualified.append(name)
    return qualified or fail("no night started: no project qualifies.\n  " + "\n  ".join(
        lacking or ["no project is registered"]))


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
    home = home_checkout()
    # Claude Code moves a background session into a worktree before its first edit, where `suede dispatch` refuses.
    settings = {"env": {lib.NIGHT_MARKER: "1"}, "worktree": {"bgIsolation": "none"}}
    code, output = lib.run(["claude", "--bg", "-n", "night · " + tonight["id"][:10], "--model", NIGHT_MODEL,
                            "--permission-mode", "auto", "--settings", json.dumps(settings),
                            night.session_prompt(tonight)], cwd=home, timeout=START_SECONDS)
    if code == 0:
        started, trouble = started_session(output, home)
    else:
        started, trouble = None, (output.strip().splitlines() or ["`claude` exited %d" % code])[-1]
    if not started:
        unknown = BACKGROUNDED.search(output)
        if unknown:
            stop_background_session(unknown.group(1), home)
        lib.log_event("night_session_failed", night=tonight["id"], error=trouble)
        return trouble
    night.hand_to(started)
    lib.log_event("night_session_started", night=tonight["id"], session=started, why=why)
    return None


def stop_background_session(short_id: str, cwd: str) -> None:
    """A session that does not stop does no harm: once it is not the night's newest, it can neither dispatch nor
    merge."""
    code, output = lib.run(["claude", "stop", short_id], cwd=cwd, timeout=30)
    if code != 0:
        note("could not stop session %s: %s" % (short_id, lib.tail(output)))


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
    listed, _ = listed_sessions(home_checkout(), "--all")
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
    project_repo(args.project)
    lib.log_event("night_skipped", night=last["id"], project=args.project, issue=args.issue, reason=reason)
    print("skipped %s #%d: %s" % (args.project, args.issue, reason))


NIGHT_PR_FIELDS = "number,url,title,state,isDraft,body,baseRefName"


def cmd_night_report(_args) -> None:
    write_night_report(night.latest() or fail("no night was ever started"))


def write_night_report(tonight: dict) -> None:
    """Writes the full report of `tonight` to its file and prints the summary."""
    events, tasks = ledger.read_events(), load_tasks()
    merged_tiers = {event["url"]: event["tier"] for event in events if event.get("event") == "merged"}
    merged, waiting = [], []
    for pick in night.picks(events, tonight["id"]):
        try:
            pr = gh_read(["pr", "view", pick.url, "--json", NIGHT_PR_FIELDS], pick.repo,
                         "cannot read " + pick.url) if pick.url else None
            if pr and pr["state"] == "MERGED":
                merged.append(night.Merged(pick, pr, merged_tiers.get(pick.url, pick.tier),
                                           revert_command(pick.repo, pr)))
                continue
        except SystemExit as unreadable:  # without GitHub, the report still says what the night did
            known = "merged, but no revert command" if pick.url in merged_tiers else "not known to be merged"
            waiting.append(night.Waiting(pick, None, "%s: %s; `suede night report` tries again" % (known, unreadable)))
            continue
        worker = [task for task in tasks.values() if task.get("night") == tonight["id"]
                  and (task["project"], task["task"]) == (pick.project, pick.task)][-1]
        waiting.append(night.Waiting(pick, pr, night.waiting_because(tonight, pick, pr, events, worker,
                                                                     shown_status(worker), last_message(worker))))
    short, full = night.report(tonight, merged, waiting, events, night.keeper_lives(), int(time.time()))
    path = lib.state_path("nights", tonight["id"] + ".md")
    with open(path, "w") as handle:
        handle.write("\n".join(full) + "\n")
    print("\n".join(short + ["Revert commands and scorecards: " + path]))


def recorded_checkout() -> Optional[str]:
    """The suede-home checkout the lock was made from, which `lock` writes first in LOCK_SOURCE, before " at "."""
    if not os.path.isfile(LOCK_SOURCE):
        return None
    return read_text(LOCK_SOURCE).split(" at ", 1)[0].strip()


def not_on_clean_main(checkout: str) -> Optional[str]:
    """Why the checkout cannot be pulled or installed from, or None.

    The plugin marketplace copies plugin/ whole and the lock copies machine/, templates/ and policy/ whole, so
    any untracked or ignored file there, __pycache__ included, would reach every session. Untracked files
    elsewhere, such as notes at the root or the ignored briefs/, do not count."""
    branch = lib.current_branch(checkout)
    if branch != SUEDE_HOME_MAIN:
        return "%s is on %s, not %s" % (checkout, branch or "a detached HEAD", SUEDE_HOME_MAIN)
    changed = must(["git", "diff", "--name-only", "HEAD"], cwd=checkout)
    if changed:
        return "%s has uncommitted changes to %s" % (checkout, ", ".join(changed.splitlines()))
    status = must(["git", "status", "--porcelain", "--untracked-files=all", "--ignored", "--"] + COPIED_DIRS,
                  cwd=checkout)
    untracked = [line[3:] for line in status.splitlines() if line[:2] in ("??", "!!")]
    if untracked:
        return "%s has files git does not track in %s or %s/: %s. Delete them, then run again." % (
            checkout, ", ".join(name + "/" for name in COPIED_DIRS[:-1]), COPIED_DIRS[-1], ", ".join(untracked))
    return None


def remove_bytecode(checkout: str) -> List[str]:
    """Deletes the __pycache__ folders under COPIED_DIRS, which running Python from the checkout writes, and
    returns them."""
    removed = []
    for name in COPIED_DIRS:
        for folder, dirs, _files in os.walk(os.path.join(checkout, name)):
            if "__pycache__" in dirs:
                dirs.remove("__pycache__")
                shutil.rmtree(os.path.join(folder, "__pycache__"))
                removed.append(os.path.relpath(os.path.join(folder, "__pycache__"), checkout))
    return removed


def pull_main(checkout: str) -> Optional[str]:
    """Fast-forwards the checkout to origin's main. Returns why it did not, or None."""
    problem = not_on_clean_main(checkout)
    if problem:
        return problem
    for args in (["fetch", "origin", SUEDE_HOME_MAIN], ["merge", "--ff-only", "origin/" + SUEDE_HOME_MAIN]):
        code, output = lib.git(args, checkout, timeout=120)
        if code != 0:
            return "`git %s` failed:\n%s" % (" ".join(args), lib.tail(output))
    return None


def pull_and_report(checkout: str) -> List[str]:
    deleted = ["deleted " + folder for folder in remove_bytecode(checkout)]
    problem = pull_main(checkout)
    return deleted + (["not pulled: " + problem] if problem else report_lines(stale(checkout)))


def cmd_merge(args) -> None:
    merge(args, automatic=False)


def cmd_automerge(args) -> None:
    merge(args, automatic=True)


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
    """The PR numbers each project's local main has reverted, for projects whose repository is still there."""
    reverted = {}
    for project, repo in {value["project"]: value["repo"] for value in load_tasks().values()}.items():
        main = lib.protected_branches(lib.load_contract(repo))[0]
        code, output = lib.run(["git", "log", "--format=%s", main], cwd=repo)
        if code != 0:
            print("reverts not read for %s: `git log %s` failed in %s" % (project, main, repo))
            continue
        reverted[project] = ledger.reverted_prs(output.splitlines())
    return reverted


def deep_merge(base, extra):
    if isinstance(base, dict) and isinstance(extra, dict):
        merged = dict(base)
        for key, value in extra.items():
            merged[key] = deep_merge(base[key], value) if key in base else value
        return merged
    if isinstance(base, list) and isinstance(extra, list):
        return base + [item for item in extra if item not in base]
    return extra


def write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")


def read_json(path: str) -> dict:
    try:
        with open(path) as handle:
            return json.load(handle)
    except OSError:
        return {}


def install_source() -> str:
    """The checkout to install from. The locked copy installs from the checkout it was locked from, whose
    directory is also the plugin marketplace, so only reviewed code on origin's main reaches ~/.claude."""
    if SOURCE_ROOT != LOCK_ROOT:
        return SOURCE_ROOT
    checkout = recorded_checkout()
    problem = not_on_clean_main(checkout)
    if not problem:
        head, origin = must(["git", "rev-parse", "HEAD", "origin/" + SUEDE_HOME_MAIN], cwd=checkout).split()
        if head != origin:
            problem = "%s is at %s, not at origin/%s (%s)" % (checkout, head[:8], SUEDE_HOME_MAIN, origin[:8])
    if problem:
        fail("install refused: " + problem)
    return checkout


def cmd_install(_args) -> None:
    source = install_source()
    current = read_json(USER_SETTINGS)
    merged = deep_merge(current, read_json(os.path.join(source, "machine", "settings.user.json")))
    if merged != current:
        if current:
            shutil.copy(USER_SETTINGS, "%s.before-suede-%d" % (USER_SETTINGS, int(time.time())))
        write_json(USER_SETTINGS, merged)
    block = memory_block(source)
    memory = read_text(USER_MEMORY) if os.path.isfile(USER_MEMORY) else ""
    if MEMORY_BEGIN in memory and MEMORY_END in memory:
        memory = memory[:memory.index(MEMORY_BEGIN)] + block + memory[memory.index(MEMORY_END) + len(MEMORY_END):]
    else:
        memory = (memory.rstrip() + "\n\n" if memory.strip() else "") + block + "\n"
    with open(USER_MEMORY, "w") as handle:
        handle.write(memory)
    if "suede-home" in read_json(KNOWN_MARKETPLACES):
        lib.run(["claude", "plugin", "marketplace", "update", "suede-home"])
    else:
        must(["claude", "plugin", "marketplace", "add", source])
    lib.run(["claude", "plugin", "uninstall", "suede@suede-home", "--scope", "user", "--keep-data"])
    must(["claude", "plugin", "install", "suede@suede-home", "--scope", "user"])
    os.makedirs(os.path.join(lib.STATE_DIR, "ledger"), exist_ok=True)
    print("user settings, user memory, and the suede plugin are installed from %s" % source)


def cmd_update(args) -> None:
    if os.geteuid() == 0:
        fail("run update as yourself, without sudo; it asks for sudo only to lock")
    if SOURCE_ROOT == LOCK_ROOT:
        fail("update runs from the suede-home checkout: ./bin/suede update")
    suede = os.path.join(SOURCE_ROOT, "bin", "suede")
    if not args.pulled:
        for folder in remove_bytecode(SOURCE_ROOT):
            print("deleted " + folder, flush=True)
        problem = pull_main(SOURCE_ROOT)
        if problem:
            fail("not pulled: " + problem)
        os.execv(suede, [suede, "update", "--pulled"])
    changes = stale(SOURCE_ROOT)
    for line in report_lines(changes):
        print(line, flush=True)
    if changes["install"]:
        cmd_install(args)
    if changes["lock"]:
        sys.stdout.flush()
        if subprocess.call(["sudo", suede, "lock"]) != 0:
            fail("`sudo %s lock` failed; the install above stands, the lock is unchanged" % suede)


def cmd_lock(_args) -> None:
    if os.geteuid() != 0:
        fail("lock writes root-owned files; run it with sudo")
    if SOURCE_ROOT == LOCK_ROOT:
        fail("run lock from the suede-home checkout, not from the locked copy")
    staging = LOCK_ROOT + ".new"
    shutil.rmtree(staging, ignore_errors=True)
    shutil.copytree(os.path.join(SOURCE_ROOT, "plugin", "scripts"), os.path.join(staging, "scripts"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    for name in LOCKED_DIRS:
        shutil.copytree(os.path.join(SOURCE_ROOT, name), os.path.join(staging, name))
    os.makedirs(os.path.join(staging, "bin"))
    shutil.copy(os.path.join(SOURCE_ROOT, "bin", "suede"), os.path.join(staging, "bin", "suede"))
    for folder, _dirs, files in os.walk(staging):
        os.chown(folder, 0, 0)
        os.chmod(folder, 0o755)
        for name in files:
            path = os.path.join(folder, name)
            os.chown(path, 0, 0)
            os.chmod(path, 0o755 if name in ("suede", "hook.py") else 0o644)
    shutil.rmtree(LOCK_ROOT, ignore_errors=True)
    os.rename(staging, LOCK_ROOT)
    managed = read_json(os.path.join(SOURCE_ROOT, "machine", "managed-settings.json"))
    existing = read_json(MANAGED_SETTINGS)
    if existing and LOCK_ROOT not in json.dumps(existing):
        shutil.copy(MANAGED_SETTINGS, "%s.before-suede-%d" % (MANAGED_SETTINGS, int(time.time())))
        managed = deep_merge(existing, managed)
    write_json(MANAGED_SETTINGS, managed)
    os.chown(MANAGED_SETTINGS, 0, 0)
    os.chmod(MANAGED_SETTINGS, 0o644)
    code, head = lib.git(["log", "-1", "--format=%h %s"], SOURCE_ROOT)
    source = "%s at %s" % (SOURCE_ROOT, head if code == 0 else "an unknown commit")
    with open(LOCK_SOURCE, "w") as handle:
        handle.write(source + "\n")
    os.chmod(LOCK_SOURCE, 0o644)
    print("locked %s and %s\nsource: %s" % (LOCK_ROOT, MANAGED_SETTINGS, source))


def file_digests(root: str) -> dict:
    digests = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            path = os.path.join(folder, name)
            with open(path, "rb") as handle:
                digests[os.path.relpath(path, root)] = hashlib.sha1(handle.read()).hexdigest()
    return digests


def differing_files(source: str, installed: str, prefix: str) -> List[str]:
    """The files added, changed or removed between the two folders, under `prefix`; just `prefix` when
    nothing is installed."""
    if not os.path.isdir(installed):
        return [prefix]
    ours, theirs = file_digests(source), file_digests(installed)
    return [prefix + "/" + path for path in set(ours) | set(theirs) if ours.get(path) != theirs.get(path)]


def same_file(source: str, installed: str) -> bool:
    if not os.path.isfile(installed):
        return False
    with open(source, "rb") as ours, open(installed, "rb") as theirs:
        return ours.read() == theirs.read()


def memory_block(checkout: str) -> str:
    return "%s\n%s\n%s" % (MEMORY_BEGIN, read_text(os.path.join(checkout, "machine", "user-claude.md")).strip(),
                           MEMORY_END)


def install_changes(checkout: str) -> List[str]:
    """What `install` would change: the cached plugin copy, the user settings, and the user memory."""
    installed = installed_plugin_path()
    paths = ["plugin"] if not installed else [
        path for part in PLUGIN_PARTS
        for path in differing_files(os.path.join(checkout, "plugin", part), os.path.join(installed, part),
                                    "plugin/" + part)]
    user = read_json(USER_SETTINGS)
    if deep_merge(user, read_json(os.path.join(checkout, "machine", "settings.user.json"))) != user:
        paths.append("machine/settings.user.json")
    if memory_block(checkout) not in (read_text(USER_MEMORY) if os.path.isfile(USER_MEMORY) else ""):
        paths.append("machine/user-claude.md")
    return sorted(paths)


def lock_changes(checkout: str) -> List[str]:
    """What `lock` would change, counting only what the locked copy uses: its scripts, its `bin/suede`, the
    managed settings, and the templates `suede init` copies."""
    paths = differing_files(os.path.join(checkout, "plugin", "scripts"), os.path.join(LOCK_ROOT, "scripts"),
                            "plugin/scripts")
    for path in ["bin/suede"] + ["templates/" + name for name in INIT_TEMPLATES]:
        if not same_file(os.path.join(checkout, path), os.path.join(LOCK_ROOT, path)):
            paths.append(path)
    if not contains(read_json(MANAGED_SETTINGS), read_json(os.path.join(checkout, "machine", "managed-settings.json"))):
        paths.append("machine/managed-settings.json")
    return sorted(paths)


def stale(checkout: str) -> dict:
    return {"install": install_changes(checkout), "lock": lock_changes(checkout)}


def report_lines(changes: dict) -> List[str]:
    if not any(changes.values()):
        return ["nothing to run"]
    return ["%s: %s" % (step, "needed (%s)" % ", ".join(paths) if paths else "current")
            for step, paths in changes.items()]


def tree_digest(root: str) -> str:
    digest = hashlib.sha1()
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            digest.update(name.encode())
            with open(os.path.join(folder, name), "rb") as handle:
                digest.update(handle.read())
    return digest.hexdigest()


def doctor_checks(source_root: str) -> List[Tuple[str, bool]]:
    managed = read_json(MANAGED_SETTINGS)
    user = read_json(USER_SETTINGS)
    checks_run = [
        ("safety floor locked (managed settings present)", bool((managed.get("sandbox") or {}).get("enabled"))),
        ("guard hook installed in managed settings", "PreToolUse" in managed.get("hooks", {})),
        ("auto mode is the default", user.get("permissions", {}).get("defaultMode") == "auto"),
        ("suede plugin installed", "suede@suede-home" in lib.run(["claude", "plugin", "list"])[1]),
        ("gitleaks installed (secret scanning)", shutil.which("gitleaks") is not None),
        ("gh authenticated", lib.run(["gh", "auth", "status"])[0] == 0),
    ]
    if source_root != LOCK_ROOT:
        source_scripts = os.path.join(source_root, "plugin", "scripts")
        checks_run.append((
            "locked scripts match this checkout",
            os.path.isdir(LOCK_ROOT) and os.path.isdir(source_scripts)
            and tree_digest(os.path.join(LOCK_ROOT, "scripts")) == tree_digest(source_scripts)))
        checks_run.append(("installed plugin matches this checkout",
                           plugin_is_current(os.path.join(source_root, "plugin"))))
        checks_run.append(("managed settings match this checkout",
                           contains(managed, read_json(os.path.join(source_root, "machine", "managed-settings.json")))))
    return checks_run


def contains(installed, source) -> bool:
    """`lock` deep-merges an earlier admin file into the managed settings, so extra keys and list items are fine."""
    if isinstance(source, dict):
        return isinstance(installed, dict) and all(
            key in installed and contains(installed[key], value) for key, value in source.items())
    if isinstance(source, list):
        return isinstance(installed, list) and all(item in installed for item in source)
    return installed == source


def installed_plugin_path() -> Optional[str]:
    """Sessions run the plugin from Claude Code's cached copy, which only `suede install` refreshes."""
    entries = (read_json(INSTALLED_PLUGINS).get("plugins") or {}).get("suede@suede-home") or []
    return entries[0].get("installPath") if entries else None


def plugin_is_current(source_plugin: str) -> bool:
    installed = installed_plugin_path()
    if not installed:
        return False
    return all(os.path.isdir(os.path.join(installed, part))
               and tree_digest(os.path.join(installed, part)) == tree_digest(os.path.join(source_plugin, part))
               for part in PLUGIN_PARTS if os.path.isdir(os.path.join(source_plugin, part)))


def cmd_doctor(_args) -> None:
    if os.path.isfile(LOCK_SOURCE):
        print("locked from %s" % read_text(LOCK_SOURCE).strip())
    if SOURCE_ROOT == LOCK_ROOT:
        print("to check the lock is current, run ./bin/suede doctor in the suede-home checkout")
    checks_run = doctor_checks(SOURCE_ROOT)
    for label, ok in checks_run:
        print("%s %s" % ("ok  " if ok else "FAIL", label))
    for line in lsp.doctor_lines(INSTALLED_PLUGINS, USER_SETTINGS):
        print(line)
    if SOURCE_ROOT != LOCK_ROOT:
        for line in report_lines(stale(SOURCE_ROOT)):
            print(line)
    if not all(ok for _label, ok in checks_run):
        sys.exit(1)


def install_file(source: str, target: str, mode: int = 0o644, overwrite: bool = True) -> None:
    if os.path.exists(target) and not overwrite:
        print("kept existing %s" % target)
        return
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copy(source, target)
    os.chmod(target, mode)
    print("wrote %s" % target)


def cmd_init(args) -> None:
    root = lib.repo_root(os.path.realpath(os.path.expanduser(args.path)))
    if not root:
        fail("%s is not a git repository" % args.path)
    templates = os.path.join(SOURCE_ROOT, "templates")
    scripts = SCRIPTS
    install_file(os.path.join(templates, "suede.json"), os.path.join(root, "suede.json"), overwrite=False)
    install_file(os.path.join(templates, "ci.yml"), os.path.join(root, ".github", "workflows", "suede-ci.yml"))
    install_file(os.path.join(templates, "suede-gate.yml"),
                 os.path.join(root, ".github", "workflows", "suede-gate.yml"))
    install_file(os.path.join(templates, "pull_request_template.md"),
                 os.path.join(root, ".github", "pull_request_template.md"))
    install_file(os.path.join(scripts, "suede", "checks.py"), os.path.join(root, ".suede", "checks.py"))
    common = must(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root)
    for hook in ("pre-commit", "pre-push"):
        install_file(os.path.join(templates, hook), os.path.join(common, "hooks", hook), mode=0o755)
    ignore = os.path.join(root, ".gitignore")
    lines = read_text(ignore).splitlines() if os.path.isfile(ignore) else []
    if ".claude/worktrees/" not in lines:
        with open(ignore, "a") as handle:
            handle.write(("\n" if lines and lines[-1] else "") + ".claude/worktrees/\n")
    if args.cloud:
        target = os.path.join(root, ".suede", "scripts")
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(scripts, target, ignore=shutil.ignore_patterns("__pycache__"))
        settings_path = os.path.join(root, ".claude", "settings.json")
        write_json(settings_path, deep_merge(read_json(settings_path),
                                             read_json(os.path.join(templates, "cloud-settings.json"))))
        print("wrote %s and %s for cloud sessions" % (target, settings_path))
    register_project(lib.main_checkout(root))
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
    skip.add_argument("--issue", required=True, type=int)
    skip.add_argument("--reason", required=True)
    add("report", cmd_night_report, "what the last night merged, left waiting and skipped; also written to a file")
    keep = add("keep", cmd_night_keep, "what `start` leaves running for the night; not for use by hand")
    keep.add_argument("--place", required=True, type=int, help="the descriptor of the keeper's lock, held by `start`")


def add_repo_choice(sub: argparse.ArgumentParser, required: bool = False) -> None:
    where = sub.add_mutually_exclusive_group(required=required)
    where.add_argument("--repo")
    where.add_argument("--project", help="a registered project name, in place of --repo")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="suede", description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.required = True

    def add(name: str, handler, summary: str):
        sub = commands.add_parser(name, help=summary)
        sub.set_defaults(handler=handler)
        return sub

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
    dispatch.add_argument("--fixes", type=int, metavar="PR",
                          help="the merged PR on this project that this task repairs; the ledger counts it as a follow-up")
    dispatch.add_argument("--fix-round", action="store_true",
                          help="resume the task's builder session with the PR's failed review or hands-on test")
    dispatch.add_argument("--issue", type=int, metavar="N",
                          help="the GitHub issue the task is for, which its merge closes; needed in the night session")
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
    add("close", cmd_close, "mark a task closed").add_argument("task_id")
    add("fetch", cmd_fetch, "fetch origin for the current repository")

    estimate = add("estimate", cmd_estimate, "estimate a task from logged agent durations")
    add_repo_choice(estimate, required=True)
    estimate.add_argument("--tier", required=True, type=tier_argument, choices=gate.TIERS)
    estimate.add_argument("--size", required=True, choices=["S", "M", "L"])

    wait = add("wait", cmd_wait, "block until a worker opens its PR or ends")
    wait.add_argument("task_id")
    wait.add_argument("--timeout", type=int, default=120, help="minutes")

    show = add("show", cmd_show, "print a PR's description and diff")
    show.add_argument("--pr", type=int)
    show.add_argument("--task")
    add_repo_choice(show)
    show.add_argument("--no-diff", action="store_true")
    show.add_argument("--final", action="store_true", help="the whole diff and earlier verdicts, for a final review")

    results = add("results", cmd_results, "print a PR's latest review, hands-on test result and CI state")
    results.add_argument("--pr", required=True, type=int)
    add_repo_choice(results)
    results.add_argument("--log", action="store_true", help="also print the failed-step log tail of each failing check")

    issues = add("issues", cmd_issues, "print a repository's GitHub issues, read-only")
    issues.add_argument("number", nargs="?", type=int, help="print this issue in full, with its comments")
    add_repo_choice(issues)
    issues.add_argument("--all", action="store_true", help="include closed issues")
    issues.add_argument("--bodies", action="store_true", help="print every issue in full, with its comments")

    issue_create = add("issue-create", cmd_issue_create, "file one GitHub issue on a repository")
    add_repo_choice(issue_create)
    issue_create.add_argument("--title", required=True)
    issue_create.add_argument("--body-file", required=True, help="sent to GitHub exactly as written")
    issue_create.add_argument("--label", action="append", help="an existing label; give it once per label")
    issue_create.add_argument("--duplicate-ok", action="store_true",
                              help="file it even when an open issue has exactly this title")

    issue_close = add("issue-close", cmd_issue_close,
                      "close an open GitHub issue that a merged PR fixed, or that duplicates another issue")
    add_repo_choice(issue_close)
    issue_close.add_argument("--issue", required=True, type=int, metavar="N")
    evidence = issue_close.add_mutually_exclusive_group(required=True)
    evidence.add_argument("--fixed-by", type=int, metavar="PR", help="a PR merged in the same repository")
    evidence.add_argument("--duplicate-of", type=int, metavar="M", help="another issue in the same repository")

    tier = add("tier", cmd_tier, "lowest tier the changed files allow")
    tier.add_argument("--pr", type=int)
    add_repo_choice(tier)
    add("check", cmd_check, "fail if stub or hack markers were added or the scoped tests fail").add_argument("--base")
    body = add("check-body", cmd_check_body, "lint a PR description or comment")
    body.add_argument("file")
    body.add_argument("--comment", action="store_true")

    pr = add("pr", cmd_pr, "run the scoped tests, push the task branch, and open or update its PR")
    pr.add_argument("--title", required=True)
    pr.add_argument("--body-file", required=True)
    pr.add_argument("--tier", type=tier_argument, choices=gate.TIERS)
    pr.add_argument("--draft", action="store_true",
                    help="open the PR as a draft, or turn it back into one, with no test run; without it the PR is "
                         "marked ready")

    verdict = add("verdict", cmd_verdict, "record a review verdict, or from a tester- worktree a hands-on test result")
    verdict.add_argument("result", choices=["pass", "fail", "blocked"])
    verdict.add_argument("--pr", required=True, type=int)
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
        sub.add_argument("--pr", required=True, type=int)
        add_repo_choice(sub)
        if handler is cmd_merge:
            sub.add_argument("--without-test", action="store_true",
                             help="merge an R0 PR whose hands-on test was blocked on the head commit")
    drift = add("drift", cmd_drift, "print the commits automatic R1 merges brought in since the last drift check")
    add_repo_choice(drift, required=True)
    drift.add_argument("--checked", action="store_true", help="record that the drift review of those commits is done")
    add("ledger", cmd_ledger, "summarize prompts, denials, tokens, and estimates").add_argument("--days", type=int, default=14)
    add("install", cmd_install, "install user settings, user memory, and the plugin")
    add("lock", cmd_lock, "install the root-owned safety floor (run with sudo)")
    update = add("update", cmd_update, "pull suede-home, then install and lock what is stale (run from the checkout)")
    update.add_argument("--pulled", action="store_true", help=argparse.SUPPRESS)
    add("doctor", cmd_doctor, "check the installation")
    init = add("init", cmd_init, "add the Suede contract, CI, and git hooks to a project")
    init.add_argument("path", nargs="?", default=".")
    init.add_argument("--cloud", action="store_true", help="also vendor hooks for cloud sessions")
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
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "work" and bool(args.repo) == bool(args.project):
        parser.error("work takes <repo> <task> or --project <name> <task>")
    refuse_when_sandboxed()
    if not night.is_night_session(claude_session()):
        args.handler(args)
        return
    refuse_at_night(args)
    with night.one_at_a_time() if args.command in ("dispatch", "automerge") else contextlib.nullcontext():
        args.handler(args)
