"""Works out where a goal's time went from its ledger events: its clock, which runs from the owner's prompt to ready to
merge and leaves out the waits on the owner, and the steps it was spent on.

`goal` is always the list of events that belong to one PR, as `ledger.pull_requests` groups them."""
import collections
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from . import gate

OUTCOME_ROLES = {"pr_opened": "build", "review_verdict": "review", "test_verdict": "test"}
WORKER_START_SOURCES = ("startup", "fork", "resume")
NOT_FINISHED = "not finished"
NO_START, CHANGED_SESSION, TURN_MISSING = (
    "not recorded: " + reason for reason in ("no start", "changed session", "a turn is missing"))
Interval = Tuple[int, int]


class Span(NamedTuple):
    stage: str
    start: int
    end: int
    task_id: Optional[str] = None


def worker_sessions(events: List[dict]) -> Set[Tuple[str, str]]:
    """Each (session, task id) where the session started, or was resumed, for that dispatch of the task.

    The worktree alone does not say so: an earlier increment's session can outlive the next dispatch there, and the
    orchestrator's own session can `cd` into it. Either one also logs a start there when it compacts or clears its
    context, so only the sources `suede dispatch` causes count."""
    return {(event.get("session"), event.get("task_id")) for event in events
            if event.get("event") == "session_start" and event.get("source") in WORKER_START_SOURCES}


def stage_spans(goal: List[dict]) -> List[Span]:
    """Each stretch of a stage that has ended: a role from its dispatch to its own outcome, and the merge wait.

    A build dispatched while the latest verdict is a fail is a fix round.
    """
    spans, started = [], {}
    latest, gate_passed = None, None
    for event in goal:
        kind, ts = event["event"], event["ts"]
        if kind == "task_dispatched":
            role = event.get("role", "build")
            started[role] = ("fix" if role == "build" and latest == "fail" else role, ts, event.get("task_id"))
            continue
        role = OUTCOME_ROLES.get(kind)
        if role in started:
            stage, start, task_id = started.pop(role)
            spans.append(Span(stage, start, ts, task_id))
        if role in ("review", "test"):
            latest = event.get("result")
            if latest in gate.GATE_RESULTS:
                gate_passed = ts
        elif kind == "merged" and gate_passed is not None:
            spans.append(Span("merge wait", gate_passed, ts))
    return spans


class Turns:
    """The `turn_ended` events, oldest first, by session and by the task whose worker ran them."""

    def __init__(self, events: List[dict]):
        workers = worker_sessions(events)
        self.by_session: Dict[str, List[dict]] = collections.defaultdict(list)
        self.by_worker_task: Dict[str, List[dict]] = collections.defaultdict(list)
        for event in events:
            if event.get("event") != "turn_ended":
                continue
            self.by_session[event.get("session")].append(event)
            if (event.get("session"), event.get("task_id")) in workers:
                self.by_worker_task[event.get("task_id")].append(event)


class Clock(NamedTuple):
    problem: Optional[str] = None  # why there is no time
    start: int = 0
    end: int = 0
    waits: List[Interval] = []

    @property
    def minutes(self) -> Optional[float]:
        return None if self.problem else uncovered(self.start, self.end, self.waits)


def uncovered(start: int, end: int, intervals: List[Interval]) -> float:
    """The minutes from `start` to `end` that no interval covers."""
    left, reached = 0, start
    for begins, ends in sorted(intervals):
        left += max(0, min(begins, end) - reached)
        reached = max(reached, min(ends, end))
    return (left + end - reached) / 60.0


def needs_hands_on_test(goal: List[dict]) -> bool:
    dispatched = [event.get("tier") for event in goal if event["event"] == "task_dispatched"]
    declared = [event.get("tier") for event in goal if event["event"] in ("pr_opened", "merged")][-1:]
    return any(gate.current_tier(tier) == gate.SENSITIVE for tier in dispatched + declared) \
        or any(event.get("raised") for event in goal)


def ready_at(goal: List[dict]) -> Optional[int]:
    """When the last pass the merge needs was recorded, or None while one is missing."""
    needed = {"review", "test"} if needs_hands_on_test(goal) else {"review"}
    passes = {}
    for event in goal:
        role = OUTCOME_ROLES.get(event["event"])
        build = event["event"] == "task_dispatched" and event.get("role", "build") == "build"
        if build or role == "build" or event.get("result") == "fail":
            passes.clear()
        elif role in needed and event.get("result") in gate.GATE_RESULTS:
            passes[role] = event["ts"]
    return max(passes.values()) if needed == set(passes) else None


def turns_from_start(goal: List[dict], turns: Turns) -> Tuple[List[dict], Optional[str]]:
    """The orchestrator's turns from the one that first named the goal, or why they are not known."""
    first = next((event for event in goal if event["event"] in ("goal_started", "task_dispatched")), None)
    if not first or first["event"] != "goal_started" or not first.get("session"):
        return [], NO_START
    if any(event["event"] == "task_dispatched" and event.get("orchestrator") != first["session"] for event in goal):
        return [], CHANGED_SESSION
    since = [turn for turn in turns.by_session[first["session"]] if turn["ts"] >= first["ts"]]
    if not since or "began" not in since[0] or since[0]["began"] > first["ts"]:
        return [], TURN_MISSING
    return since, None


def owner_waits(turns: List[dict], end: int) -> Optional[List[Interval]]:
    """Each stretch before `end` from a turn that left nothing running to the owner's next prompt, or None when the
    turn that ended one is not recorded. A prompt typed while the turn still ran makes no wait."""
    waits = []
    for turn, following in zip(turns, turns[1:] + [{}]):
        if turn["pending"] or turn["ts"] >= end:
            continue
        if "began" not in following:
            return None
        if following["owner"] and following["began"] > turn["ts"]:
            waits.append((turn["ts"], following["began"]))
    return waits


def goal_clock(goal: List[dict], turns: Turns, now: Optional[int] = None) -> Clock:
    """The goal's clock when it was ready to merge; with `now`, the clock of a goal that is still running."""
    since, problem = turns_from_start(goal, turns)
    if problem in (NO_START, CHANGED_SESSION):
        return Clock(problem)
    end = ready_at(goal) if now is None else now
    if end is None:
        return Clock(NOT_FINISHED)
    waits = owner_waits(since, end)
    if problem or waits is None:
        return Clock(TURN_MISSING)
    return Clock(None, since[0]["began"], end, waits)


def plan_span(goal: List[dict], turns: Turns) -> Optional[Clock]:
    """The clock from the goal's start to its first dispatch."""
    dispatch = next((event["ts"] for event in goal if event["event"] == "task_dispatched"), None)
    if dispatch is None:
        return None
    plan = goal_clock(goal, turns, now=dispatch)
    return None if plan.problem else plan


def ci_interval(goal: List[dict]) -> Optional[Interval]:
    """When the checks on the merged head commit ran, as `suede merge` recorded it."""
    return next(((event["ci_started"], event["ci_started"] + event["ci_seconds"]) for event in goal
                 if "ci_started" in event), None)


def extra_steps(goal: List[dict], turns: Turns, ci: Optional[Interval]) -> Dict[str, float]:
    """Minutes of the steps that are not a stage: `plan`, `CI` and `gaps`, each only when it is known."""
    minutes = {}
    plan, whole = plan_span(goal, turns), goal_clock(goal, turns)
    if plan:
        minutes["plan"] = plan.minutes
    if ci:
        minutes["CI"] = (ci[1] - ci[0]) / 60.0
    if not whole.problem:
        running = [(span.start, span.end) for span in stage_spans(goal)] + whole.waits + ([ci] if ci else [])
        if plan:
            running.append((plan.start, plan.end))
        minutes["gaps"] = uncovered(whole.start, whole.end, running)
    return minutes


def claude_minutes(span: Span, turns: Turns) -> Optional[float]:
    """The minutes of the span in which Claude was working, or None when the worker's last turn was not recorded."""
    worked = {turn["began"]: turn for turn in turns.by_worker_task[span.task_id]
              if "claude_seconds" in turn and turn["began"] < span.end}
    if not any(turn["ts"] >= span.end for turn in worked.values()):
        return None
    return min(sum(turn["claude_seconds"] for turn in worked.values()), span.end - span.start) / 60.0


def splits(goal: List[dict], turns: Turns) -> Dict[str, Tuple[float, float]]:
    """Per stage a worker ran, the minutes Claude was working and the minutes spent on commands and checks."""
    by_stage = collections.defaultdict(list)
    for span in stage_spans(goal):
        by_stage[span.stage].append(((span.end - span.start) / 60.0, claude_minutes(span, turns)))
    return {stage: (sum(claude for _, claude in parts), sum(whole - claude for whole, claude in parts))
            for stage, parts in by_stage.items() if all(claude is not None for _, claude in parts)}
