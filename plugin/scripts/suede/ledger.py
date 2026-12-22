"""Reads the events `suede` and the hooks record in the ledger, and works out where each PR's time went."""
import collections
import datetime
import json
import statistics
from typing import Dict, List, NamedTuple, Optional, Tuple

from . import clock, gate, host, lib

STAGES = ("build", "review", "test", "fix", "merge wait")
STEPS = ("plan", "build", "fix", "review", "test", "CI", "gaps", "merge wait")
EXTRA_STEPS = ("plan", "CI", "gaps")
SLUG_EVENTS = ("goal_started", "goal_warned", "task_dispatched", "check_run")
TARGET_MINUTES, LIMIT_MINUTES = 20, 45
NEVER_RAN, NOT_RECORDED = "-", "not recorded"
TEST_RESULTS = ("pass", "fail", "blocked")


def read_events() -> List[dict]:
    try:
        lines = open(lib.state_path("ledger", "events.jsonl")).read().splitlines()
    except OSError:
        return []
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def attested_results(events: List[dict], kind: str, url: str) -> List[Tuple[str, str]]:
    """Each (result, sha) `suede verdict` logged as `kind` for the PR with a guard attestation, oldest first.

    A verdict logged before attestations existed names no session the guard vouched for, so it does not count.
    """
    return [(event["result"], event["sha"]) for event in events
            if event.get("event") == kind and event.get("url") == url and event.get("attestation")]


def raised(events: List[dict], url: str) -> bool:
    return any(event.get("event") == "review_verdict" and event.get("url") == url and event.get("raised")
               for event in events)


def dispatched_tier(events: List[dict], project: str, task: str) -> Optional[str]:
    """The most severe tier any session of the task was dispatched at, or None when none was."""
    tiers = [gate.current_tier(event.get("tier")) for event in events
             if event.get("event") == "task_dispatched" and event.get("project") == project
             and event.get("task") == task and event.get("tier")]
    return gate.most_severe(*tiers) if tiers else None


def automatic_standard_merges(events: List[dict], project: str) -> List[dict]:
    """The `merged` events of the project's PRs that `suede automerge` merged as R1, oldest first."""
    return [event for event in events if event.get("event") == "merged" and event.get("project") == project
            and event.get("automatic") and gate.current_tier(event.get("tier")) == gate.STANDARD]


def since_drift_check(events: List[dict], project: str) -> Tuple[List[dict], bool]:
    """The project's automatic R1 merges logged after its last `drift_checked` event, and whether it has one."""
    checks = [index for index, event in enumerate(events)
              if event.get("event") == "drift_checked" and event.get("project") == project]
    later = events[checks[-1] + 1:] if checks else events
    return automatic_standard_merges(later, project), bool(checks)


def fix_tasks(events: List[dict], project: str) -> Dict[int, str]:
    """Each PR number on the project that a task was dispatched with `--fixes` for, with that task."""
    return {event["fixes"]: event.get("task") for event in events
            if event.get("event") == "task_dispatched" and event.get("project") == project and event.get("fixes")}


def reference(pr: host.PullRequest) -> dict:
    """What an event or a task's record keeps beside the pull request's link."""
    return {"pr_id": pr.id, "pr_shown": pr.shown}


def pr_of(event: dict) -> Optional[Tuple[host.Id, str]]:
    """The id and the shown form of the pull request that the event is about. One from 0.14 or before has only the
    link."""
    return (event["pr_id"], event["pr_shown"]) if "pr_id" in event else host.pull_request_at(event.get("url") or "")


def verdict_with_text(events: List[dict], text_hash: str, url: str) -> Optional[dict]:
    """The event of another PR on which a review or hands-on test verdict with this text was recorded."""
    for event in events:
        if event.get("event") in ("review_verdict", "test_verdict") and event.get("text_hash") == text_hash \
                and event.get("url") != url:
            return event
    return None


class Grouped(NamedTuple):
    prs: Dict[str, dict]  # by URL, in order of first appearance
    open_for: Dict[tuple, str]  # the URL of the PR each (project, task) has open
    waiting: Dict[tuple, List[dict]]  # the events of each (project, task) whose next PR is not open yet


def grouped(events: List[dict]) -> Grouped:
    """Each PR the events name, with the events that belong to it.

    An event that names only its project and task belongs to the PR they have open. One logged before that PR is
    opened, or after it merged, waits for the next PR the same project and task open.
    """
    prs, open_for, waiting = {}, {}, {}
    for event in events:
        kind = event.get("event")
        slug = (event.get("project"), event.get("task"))
        if kind in SLUG_EVENTS:
            if slug in open_for:
                prs[open_for[slug]]["events"].append(event)
            else:
                waiting.setdefault(slug, []).append(event)
            continue
        if kind not in ("pr_opened", "review_verdict", "test_verdict", "merged"):
            continue
        found = pr_of(event)
        if not found:
            continue
        pr = prs.setdefault(event["url"], {"url": event["url"], "id": found[0], "shown": found[1],
                                           "project": event.get("project"), "task": event.get("task"),
                                           "tier": None, "events": []})
        if kind == "pr_opened":
            pr["events"] += waiting.pop(slug, [])
            open_for[slug] = event["url"]
        pr["events"].append(event)
        pr["tier"] = gate.current_tier(event.get("tier")) or pr["tier"]
        if kind == "merged":
            open_for = {key: value for key, value in open_for.items() if value != event["url"]}
    return Grouped(prs, open_for, waiting)


def pull_requests(events: List[dict]) -> List[dict]:
    return list(grouped(events).prs.values())


def unmerged_goal(events: List[dict], project: str, task: str) -> List[dict]:
    """The events of the goal a project and task are on now, whether or not its PR is open yet."""
    prs, open_for, waiting = grouped(events)
    slug = (project, task)
    return prs[open_for[slug]]["events"] if slug in open_for else waiting.get(slug, [])


def stages(pr: dict) -> dict:
    """Minutes per stage (or NEVER_RAN, NOT_RECORDED), `rounds`: each review's (result, findings, notes), and `tests`:
    each hands-on test's result."""
    ran, rounds, tests = {"build", "merge wait"}, [], []
    latest = None
    for event in pr["events"]:
        kind = event["event"]
        role = event.get("role", "build") if kind == "task_dispatched" else clock.OUTCOME_ROLES.get(kind)
        if kind == "task_dispatched":
            ran.add("fix" if role == "build" and latest == "fail" else role)
        elif role in ("review", "test"):
            ran.add(role)
            latest = event.get("result")
            if role == "review":
                rounds.append((latest, event.get("findings"), event.get("notes")))
            else:
                tests.append("?" if latest is None else latest)
    minutes = {stage: [] for stage in STAGES}
    for span in clock.stage_spans(pr["events"]):
        minutes[span.stage].append((span.end - span.start) / 60.0)
    shown = {stage: sum(minutes[stage]) if minutes[stage] else NOT_RECORDED if stage in ran else NEVER_RAN
             for stage in STAGES}
    return dict(shown, rounds=rounds, tests=tests)


def follow_ups(pr: dict, events: List[dict], reverted: Dict[str, List[int]]) -> int:
    """Tasks dispatched with `--fixes` naming this PR on its project, plus reverts of it on the project's main."""
    fixing = {event.get("task") for event in events
              if event.get("event") == "task_dispatched" and event.get("fixes") == pr["id"]
              and event.get("project") == pr["project"]}
    return len(fixing) + reverted.get(pr["project"], []).count(pr["id"])


def shown_minutes(value) -> str:
    return "%.1fm" % value if isinstance(value, float) else value


def review_line(rounds: List[tuple], findings: str, follow: int) -> str:
    failed = sum(1 for result, _, _ in rounds if result == "fail")
    return "review rounds %d (%d failed) · %s · follow-ups %d" % (len(rounds), failed, findings, follow)


def tests_summary(results: List[str]) -> str:
    """How many runs ended each way: pass, fail and blocked first, then any other result as it was recorded."""
    if not results:
        return "tests " + NEVER_RAN
    counts = collections.Counter(results)
    order = [result for result in TEST_RESULTS if result in counts] + \
            [result for result in counts if result not in TEST_RESULTS]
    return "tests %d: %s" % (len(results), ", ".join("%d %s" % (counts[result], result) for result in order))


def per_round(counts: List[Optional[int]]) -> str:
    return ", ".join("?" if count is None else str(count) for count in counts) or "-"


def pr_block(pr: dict, shown: dict, follow: int) -> List[str]:
    findings = per_round([count for _, count, _ in shown["rounds"]])
    notes = per_round([count for _, _, count in shown["rounds"]])
    tests = ", ".join(shown["tests"]) or NEVER_RAN
    return ["  %s · %s · %s · %s" % (pr["project"], pr["task"], pr["tier"], pr["shown"]),
            "    " + " · ".join("%s %s" % (stage, shown_minutes(shown[stage])) for stage in STAGES),
            "    " + review_line(shown["rounds"], "findings %s · notes %s" % (findings, notes), follow) + " · tests " + tests]


def tier_block(tier: str, rows: List[tuple]) -> List[str]:
    """`rows` holds each PR's (stages, follow-ups)."""
    medians = []
    for stage in STAGES:
        recorded = [shown[stage] for shown, _ in rows if isinstance(shown[stage], float)]
        if recorded:
            medians.append("%s %s (%d)" % (stage, shown_minutes(statistics.median(recorded)), len(recorded)))
        else:
            ran = any(shown[stage] == NOT_RECORDED for shown, _ in rows)
            medians.append("%s %s" % (stage, NOT_RECORDED if ran else NEVER_RAN))
    rounds = [entry for shown, _ in rows for entry in shown["rounds"]]
    failed = [count for result, count, _ in rounds if result == "fail"]
    counted = [count for count in failed if count is not None]
    mean = "%.1f" % statistics.mean(counted) if counted else "?" if failed else "-"
    return ["  %s · %d PRs" % (tier, len(rows)),
            "    median " + " · ".join(medians),
            "    " + review_line(rounds, "%s findings per failed round" % mean, sum(follow for _, follow in rows))
            + " · " + tests_summary([result for shown, _ in rows for result in shown["tests"]])]


def goal_line(goal: clock.Clock) -> str:
    return "goal " + (goal.problem or shown_minutes(goal.minutes))


def step_minutes(pr: dict, turns: clock.Turns, ci: Optional[clock.Interval]) -> Dict[str, float]:
    """The minutes of each step that has a recorded time."""
    shown = stages(pr)
    minutes = {stage: shown[stage] for stage in STAGES if isinstance(shown[stage], float)}
    return dict(minutes, **clock.extra_steps(pr["events"], turns, ci))


def time_block(pr: dict, goal: clock.Clock, minutes: Dict[str, float], turns: clock.Turns) -> List[str]:
    lines = ["    " + goal_line(goal),
             "    " + " · ".join("%s %s" % (step, shown_minutes(minutes.get(step, NEVER_RAN))) for step in EXTRA_STEPS)]
    splits = clock.splits(pr["events"], turns)
    if splits:
        lines.append("    Claude / commands and checks: " + " · ".join(
            "%s %.1fm / %.1fm" % ((step,) + splits[step]) for step in STEPS if step in splits))
    runs = [event for event in pr["events"] if event["event"] == "check_run"]
    if runs:
        lines.append("    tests and builds Suede ran %d: %.1fm, after waiting %.1fm for a turn" % (
            len(runs), sum(run["seconds"] for run in runs) / 60.0, sum(run["waited"] for run in runs) / 60.0))
    return lines


def time_line(events: List[dict], url: str, ci: Optional[clock.Interval]) -> str:
    """The goal's minutes, then each step of the PR that ran, for the merge messages."""
    pr = grouped(events).prs.get(url, {"events": []})
    turns = clock.Turns(events)
    minutes, splits = step_minutes(pr, turns, ci), clock.splits(pr["events"], turns)
    parts = ["Time: " + goal_line(clock.goal_clock(pr["events"], turns))]
    for step in STEPS:
        if step in minutes:
            split = " (Claude %.1fm, commands %.1fm)" % splits[step] if step in splits else ""
            parts.append("%s %s%s" % (step, shown_minutes(minutes[step]), split))
    return " · ".join(parts)


def goals_summary(goals: List[clock.Clock]) -> str:
    done = [goal.minutes for goal in goals if not goal.problem]
    unfinished = sum(1 for goal in goals if goal.problem == clock.NOT_FINISHED)
    times = "median %s of %d · %d within %dm · %d within %dm" % (
        shown_minutes(statistics.median(done)), len(done), sum(1 for minutes in done if minutes <= TARGET_MINUTES),
        TARGET_MINUTES, sum(1 for minutes in done if minutes <= LIMIT_MINUTES), LIMIT_MINUTES) \
        if done else "none finished and recorded"
    return "goals: %s · %d not recorded · %d not finished" % (times, len(goals) - len(done) - unfinished, unfinished)


def times_row(name: str, merged: List[dict]) -> str:
    """The median of each step over the merged PRs' `times`, each with how many of them recorded it."""
    medians = []
    for step in ("goal",) + STEPS:
        recorded = [times[step] for times in merged if step in times]
        medians.append("%s %s" % (step, "%s (%d)" % (shown_minutes(statistics.median(recorded)), len(recorded))
                                  if recorded else NEVER_RAN))
    return "  %s · %d goal%s merged · %s" % (name, len(merged), "" if len(merged) == 1 else "s", " · ".join(medians))


def merged_tables(rows: List[Tuple[dict, dict]], since: float) -> List[str]:
    """A row of medians per week and per project for the PRs merged since `since`; `rows` holds each (PR, times)."""
    weeks, projects = collections.defaultdict(list), collections.defaultdict(list)
    for pr, times in rows:
        merged = next((event["ts"] for event in pr["events"] if event["event"] == "merged"), None)
        if merged is None or merged < since:
            continue
        day = datetime.date.fromtimestamp(merged)
        weeks[day - datetime.timedelta(days=day.weekday())].append(times)
        projects[pr["project"]].append(times)
    if not weeks:
        return []
    return ["by week merged (medians, each with how many tasks it rests on; steps can overlap, such as CI during a "
            "review, so they do not add up to the goal):"] + \
        [times_row("week of %s" % week, weeks[week]) for week in sorted(weeks)] + \
        ["by project merged:"] + [times_row(project, projects[project]) for project in sorted(projects)]


def report(events: List[dict], since: float, reverted: Dict[str, List[int]]) -> List[str]:
    """The block of each PR with any event since `since`, a summary of their goals and one per tier, and the times of
    the merged ones by week and by project."""
    rows = [(pr, stages(pr), follow_ups(pr, events, reverted)) for pr in pull_requests(events)
            if any(event["ts"] >= since for event in pr["events"])]
    if not rows:
        return []
    turns = clock.Turns(events)
    goals, timed = [], []
    lines = ["pull requests:"]
    for pr, shown, follow in rows:
        goal = clock.goal_clock(pr["events"], turns)
        minutes = step_minutes(pr, turns, clock.ci_interval(pr["events"]))
        lines += pr_block(pr, shown, follow) + time_block(pr, goal, minutes, turns)
        goals.append(goal)
        timed.append((pr, minutes if goal.problem else dict(minutes, goal=goal.minutes)))
    lines.append(goals_summary(goals))
    lines.append("by tier:")
    for tier in sorted({pr["tier"] for pr, _, _ in rows}):
        lines += tier_block(tier, [(shown, follow) for pr, shown, follow in rows if pr["tier"] == tier])
    return lines + merged_tables(timed, since)
