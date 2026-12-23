"""`suede session-review`: which finished tasks are due for a look at how the work went, and the record of one task that
the `session-reviewer` agent reads."""
import collections
import time
from typing import Dict, List, NamedTuple, Optional, Tuple

from . import cli, clock, gate, ledger, lib, night, session, session_review_setting

PROJECT = "create-suede"  # every issue goes there: its design is what a review looks at
DONE = ("merged", "closed")
SLOW_BUILD = 2  # times its estimate
DENIAL_MARKS = ("denied_for_worker", "denied_for_night")
Slug = Tuple[str, str]


# When a review is due


def started_builds(tasks: Dict[str, dict], events: List[dict]) -> Dict[Slug, List[dict]]:
    """The builds of each task that a session ever started for, oldest first, without those closed before one did."""
    started = {task_id for _, task_id in clock.worker_sessions(events)}
    builds, worked_on = collections.defaultdict(list), set()
    for task_id, record in sorted(tasks.items(), key=lambda item: item[1]["started"]):
        slug = record["project"], record["task"]
        if record["role"] == "build" and (task_id in started or record["status"] != "closed"):
            builds[slug].append(record)
            worked_on.update([slug] if task_id in started else [])
    return {slug: found for slug, found in builds.items() if slug in worked_on}


def due(tasks: Dict[str, dict], events: List[dict], since: int) -> List[Slug]:
    reviewed = {(event["project"], event["task"]) for event in events if event.get("event") == "session_reviewed"}
    return [slug for slug, builds in started_builds(tasks, events).items()
            if builds[-1]["status"] in DONE and builds[0]["started"] >= since and slug not in reviewed]


def print_due() -> None:
    since = session_review_setting.on_since()
    if since is None or night.is_night_session(cli.claude_session()):
        return
    for project, task in due(cli.load_tasks(), ledger.read_events(), since):
        print("session review due: %s · %s" % (project, task))


# The record of one task


class Dispatch(NamedTuple):
    event: dict
    name: str
    minutes: Optional[float]  # to its pull request or verdict
    sessions: List[str]


def events_of(events: List[dict], slug: Slug) -> List[dict]:
    """The task's events, from all of its pull requests."""
    prs, _, waiting = ledger.grouped(events)
    own = waiting.get(slug, []) + [event for pr in prs.values() if (pr["project"], pr["task"]) == slug
                                   for event in pr["events"]]
    wanted = set(map(id, own))
    return [event for event in events if id(event) in wanted]


def dispatches(events: List[dict], goal: List[dict]) -> List[Dispatch]:
    minutes = {span.task_id: (span.end - span.start) / 60.0 for span in clock.stage_spans(goal)}
    sessions = sorted(clock.worker_sessions(events), key=str)
    found = []
    for event in goal:
        if event["event"] != "task_dispatched":
            continue
        name, task_id = event["role"], event["task_id"]
        if event.get("fix_round"):
            name += ", fix round"
        elif event.get("increment"):
            name += ", increment %d" % event["increment"]
        found.append(Dispatch(event, name, minutes.get(task_id), [each for each, owner in sessions if owner == task_id]))
    return found


def prompts_and_denials(events: List[dict], sent: List[Dispatch]) -> Tuple[List[dict], List[dict]]:
    """Those of the workers' sessions. Most are logged without a task id."""
    sessions = {each for dispatch in sent for each in dispatch.sessions}
    prompts, denials = [], []
    for event in events:
        if event.get("event") in ("permission_request", "permission_denied") and event.get("session") in sessions:
            denied = event["event"] == "permission_denied" or any(event.get(mark) for mark in DENIAL_MARKS)
            (denials if denied else prompts).append(event)
    return prompts, denials


def reasons(merged: bool, sent: List[Dispatch], verdicts: List[dict], denials: List[dict],
            goal: clock.Clock) -> List[str]:
    """Why the task did not go cleanly. A goal whose time is not known counts: it may have been a long one."""
    found = [] if merged else ["not merged"]
    results = collections.Counter(verdict.get("result") for verdict in verdicts)
    for count, noun in ((sum(1 for each in sent if each.event.get("fix_round")), "fix round"),
                        (results["fail"], "failed verdict"), (results["blocked"], "blocked verdict"),
                        (len(denials), "denial")):
        if count:
            found.append(cli.counted_noun(count, noun))
    first = next(each for each in sent if each.event["role"] == "build")
    if first.minutes is None:
        found.append("first build opened no pull request")
    elif first.minutes > SLOW_BUILD * first.event["estimate_min"]:
        found.append("first build took %s, estimated %dm"
                     % (ledger.shown_minutes(first.minutes), first.event["estimate_min"]))
    if goal.problem:
        found.append(ledger.goal_line(goal))
    elif goal.minutes > ledger.LIMIT_MINUTES:
        found.append("goal took %s, over %dm" % (ledger.shown_minutes(goal.minutes), ledger.LIMIT_MINUTES))
    return found


def shown_time(event: dict) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(event["ts"]))


def dispatch_line(sent: Dispatch) -> str:
    event = sent.event
    return "  %s %s · %s/%s · estimated %dm, %s" % (
        shown_time(event), sent.name, gate.current_tier(event["tier"]),
        event["size"], event["estimate_min"],
        "no result" if sent.minutes is None else "took " + ledger.shown_minutes(sent.minutes))


def verdict_line(verdict: dict) -> str:
    counts = ["%s %s" % (name, verdict.get(name, "?")) for name in ("findings", "notes")]
    return " · ".join(["  %s %s" % (clock.OUTCOME_ROLES[verdict["event"]], verdict["result"])] + counts)


def prompt_line(kind: str, event: dict) -> str:
    """Only the first words of a command, which can hold a secret further on."""
    return "  %s %s %s: %s" % (shown_time(event), kind, event["tool"], " ".join(event["input"].split()[:3]))


def transcript_line(name: str, session_id: Optional[str]) -> str:
    return "  %s: %s" % (name, session_id and session.transcript_of(session_id) or ledger.NOT_RECORDED)


def record(slug: Slug, newest_build: dict, events: List[dict]) -> List[str]:
    goal = events_of(events, slug)
    sent = dispatches(events, goal)
    verdicts = [event for event in goal if event["event"] in ("review_verdict", "test_verdict")]
    prompts, denials = prompts_and_denials(events, sent)
    goal_clock, stages = clock.goal_clock(goal, clock.Turns(events)), ledger.stages({"events": goal})
    why = reasons(newest_build["status"] == "merged", sent, verdicts, denials, goal_clock)
    prs = dict.fromkeys(event["url"] for event in goal if event["event"] == "pr_opened")
    increments = sum(1 for each in sent if each.event.get("increment") and not each.event.get("fix_round"))
    fix_rounds = sum(1 for each in sent if each.event.get("fix_round"))
    return ["not clean: " + "; ".join(why) if why else "clean",
            "task: %s · %s, %s" % (slug + (newest_build["status"],))] + \
        ["PR: " + url for url in prs or [ledger.NOT_RECORDED]] + \
        [ledger.goal_line(goal_clock),
         " · ".join("%s %s" % (stage, ledger.shown_minutes(stages[stage])) for stage in ledger.STAGES),
         "dispatches: %s, %s" % (cli.counted_noun(fix_rounds, "fix round"),
                                 cli.counted_noun(increments, "later increment"))] + \
        list(map(dispatch_line, sent)) + \
        ["verdicts: %d" % len(verdicts)] + list(map(verdict_line, verdicts)) + \
        ["prompts and denials: %s, %s" % (cli.counted_noun(len(prompts), "prompt"),
                                          cli.counted_noun(len(denials), "denial"))] + \
        [prompt_line("prompt", event) for event in prompts] + [prompt_line("denied", event) for event in denials] + \
        ["transcripts:"] + \
        [transcript_line(each.name, session_id) for each in sent for session_id in each.sessions or [None]] + \
        [transcript_line("orchestrator", session_id)
         for session_id in dict.fromkeys(each.event.get("orchestrator") for each in sent)]


def cmd_session_review(args) -> None:
    cli.refuse_in_worker("session-review")
    if session_review_setting.on_since() is None:
        cli.fail("session review is off, so nothing was logged; the person turns it on with "
                 "`suede config session-review on`")
    slug, events = (args.project, args.task), ledger.read_events()
    builds = started_builds(cli.load_tasks(), events).get(slug)
    if not builds:
        cli.fail("no build of %s · %s was ever started; nothing was logged" % slug)
    if builds[-1]["status"] not in DONE:
        cli.fail("%s · %s is not finished: its newest build is %s; nothing was logged" % (
            slug + (cli.shown_status(builds[-1]),)))
    print("\n".join(record(slug, builds[-1], events)), flush=True)
    lib.log_event("session_reviewed", project=args.project, task=args.task)


# The setting


def doctor_lines() -> List[str]:
    return ["session review is on: Claude looks at how each finished task went, and asks before it files an issue on %s"
            % PROJECT] if session_review_setting.on_since() is not None else []


def cmd_setting(args) -> None:
    cli.person_only("config session-review")
    if args.action == "off":
        session_review_setting.turn_off()
        print("\u2713 Session review is off.")
        return
    if PROJECT not in cli.read_projects():
        cli.fail("no project called %s is on your list, and that is where the issues go. Nothing was changed. "
                 "`suede add <folder>` puts it there." % PROJECT)
    session_review_setting.turn_on()
    print("\u2713 Session review is on, for tasks that Claude starts from here on.")


def register(add) -> None:
    review = add("session-review", cmd_session_review, "print how a finished task went, and record that it was reviewed")
    review.add_argument("--project", required=True)
    review.add_argument("--task", required=True)
    setting = add("session-review-setting", cmd_setting,
                  "turn session reviews on or off; `suede config session-review` asks for it")
    setting.add_argument("action", choices=["on", "off"])
