"""Risk tiers and the merge gate. Pure decisions over data, so they are testable without a host."""
import datetime
import json
import re
from typing import Dict, List, NamedTuple, Optional, Tuple

from . import checks
from .host_types import Id

ALWAYS_HIGH_RISK = [
    ".github/**", ".tangled/**", ".claude/**", ".suede/**", "suede.json",
    "**/migrations/**", "**/*.tf", "Dockerfile", "docker-compose*.yml",
]
TIER_MARKER = re.compile(r"<!--\s*suede:\s*tier=([RT][0-2])\b[^>]*-->")
REVIEW_MARKER = "<!-- suede-review: %s %s -->"
VERDICT_MARKER = re.compile(re.escape(REVIEW_MARKER) % ("(pass|fail)", "([0-9a-f]+)"))
RAISE_MARKER = "<!-- suede-review: raised to R0 -->"
TEST_MARKER = "<!-- suede-test: %s %s -->"
TEST_RESULT_MARKER = re.compile(re.escape(TEST_MARKER) % ("(pass|fail|blocked)", "([0-9a-f]+)"))
TEST_STATES = {None: "the current head commit has no hands-on test; an R0 PR needs a tester run after its review passes",
               "pass": "the hands-on test passed on the current head commit",
               "fail": "the hands-on test failed on the current head commit",
               "blocked": "the hands-on test was blocked on the current head commit"}
GATE_RESULTS = ("pass", "blocked")
PASSING_BUCKETS = {"pass", "skipping"}
GREEN_CONCLUSION = "success"
RED_CONCLUSIONS = {"failure", "timed_out", "startup_failure"}
SENSITIVE, STANDARD, ROUTINE = "R0", "R1", "R2"
TIERS = (SENSITIVE, STANDARD, ROUTINE)
TIER_NAMES = {SENSITIVE: "sensitive", STANDARD: "standard", ROUTINE: "routine"}
RISK = {ROUTINE: 0, STANDARD: 1, SENSITIVE: 2}
FORMER_TIERS = {"T2": SENSITIVE, "T1": STANDARD, "T0": ROUTINE}


def current_tier(label: Optional[str]) -> Optional[str]:
    """The tier a label recorded in a PR marker, `tasks.json` or the ledger stands for today.

    PRs, tasks and events recorded before the rename carry the old labels, and are never rewritten.
    """
    return FORMER_TIERS.get(label, label)


def renamed_tier_message(label: str) -> str:
    tier = FORMER_TIERS[label]
    return "%s is now %s (%s)" % (label, tier, TIER_NAMES[tier])


def tier_floor(files: List[str], contract: Optional[dict]) -> str:
    """The lowest tier the changed files allow. Declared tiers can be higher, never lower."""
    contract = contract or {}
    if any(checks.glob_match(name, ALWAYS_HIGH_RISK + (contract.get("high_risk_paths") or [])) for name in files):
        return SENSITIVE
    auto = contract.get("auto_merge_paths") or []
    if files and auto and all(checks.glob_match(name, auto) for name in files):
        return ROUTINE
    return STANDARD


def declared_tier(body: str) -> Optional[str]:
    match = TIER_MARKER.search(body or "")
    return current_tier(match.group(1)) if match else None


def most_severe(*tiers: Optional[str]) -> str:
    return max((tier for tier in tiers if tier), key=RISK.get)


def raised_in(comments: List[str]) -> bool:
    """A raise counts wherever it was posted: a forged one only holds the PR back for the user."""
    return any(RAISE_MARKER in body for body in comments)


def effective_tier(declared: Optional[str], floor: str) -> str:
    if declared and RISK[declared] > RISK[floor]:
        return declared
    return floor


def results(marker, comments: List[str]) -> List[Tuple[str, str]]:
    """Every (result, sha) the marker records, oldest first."""
    return [match.groups() for body in comments for match in marker.finditer(body)]


def latest_verdict(comments: List[str]) -> Optional[Tuple[str, str]]:
    found = results(VERDICT_MARKER, comments)
    return found[-1] if found else None


class Step(NamedTuple):
    """A commit on the PR branch's own first-parent line, as git reports it."""
    sha: str
    parents: int
    second_parent_on_base: bool
    matches_git_merge: bool  # its tree is exactly what git's own merge of its two parents produces


class Standing(NamedTuple):
    """A recorded result that stands for the head commit."""
    result: str
    sha: str  # the commit it was recorded on
    merges: int  # the clean merges from the base it was carried over to reach the head


def standing(found: List[Tuple[str, str]], head_sha: str, line: List[Step]) -> Optional[Standing]:
    """The latest of the recorded (result, sha) pairs, when it stands for the head: recorded on the head itself, or
    on a commit of `line` (the branch's first-parent line, newest first) that only clean merges from the base follow.

    A merge whose tree is git's own merge of the base into a recorded commit changes nothing that was not
    already on the base, so the result still describes it. Any other commit needs a result of its own.
    """
    if not found:
        return None
    result, sha = found[-1]
    if sha == head_sha:
        return Standing(result, sha, 0)
    shas = [step.sha for step in line]
    if sha not in shas:
        return None
    after = line[:shas.index(sha)]
    if all(step.parents == 2 and step.second_parent_on_base and step.matches_git_merge for step in after):
        return Standing(result, sha, len(after))
    return None


def passed(review: Optional[Standing]) -> bool:
    return review is not None and review.result == "pass"


def merge_blockers(pr: dict, check_buckets: List[str], review: Optional[Standing],
                   posted_review: Optional[Standing]) -> List[str]:
    """`review` is the attested review result that stands for the head; `posted_review` the one the comments show."""
    blockers = pr_blockers(pr, check_buckets)
    if passed(posted_review) and not passed(review):
        blockers.append(unattested("review", posted_review))
    elif not passed(review):
        blockers.append("no passing fresh-session review for the current head commit")
    return blockers


def may_go_unreviewed(built_by_claude: bool, raised: bool, records: List[List[Tuple[str, str]]]) -> bool:
    """Whether a person may merge without a review and a hands-on test: only what no worker built, and only while there
    never was one. Once there was, on whichever commit, the gate holds in full."""
    return not built_by_claude and not raised and not any(records)


def pr_blockers(pr: dict, check_buckets: List[str]) -> List[str]:
    """What holds every merge, reviewed or not."""
    blockers = []
    if pr.get("state") != "OPEN":
        blockers.append("PR is %s, not open" % str(pr.get("state")).lower())
    if pr.get("isDraft"):
        blockers.append("PR is a draft")
    if not check_buckets:
        blockers.append("no CI checks ran on this PR; every merge requires passing CI")
    elif any(bucket not in PASSING_BUCKETS for bucket in check_buckets):
        pending = sum(1 for bucket in check_buckets if bucket == "pending")
        blockers.append("CI is not green (%d pending, %d not passing)"
                        % (pending, sum(1 for b in check_buckets if b not in PASSING_BUCKETS) - pending))
    return blockers


def red_runs(runs: List[dict], workflows: List[str]) -> List[str]:
    """The URL of the run that makes each red workflow red, from push runs on the base branch.

    A workflow's newest run that concluded green or red decides; cancelled and unfinished runs say nothing about the
    code. `workflows` are the workflow files on the base: the last failure of a deleted one no longer counts.
    """
    deciding = {}
    for run in sorted(runs, key=lambda run: run["created_at"], reverse=True):
        workflow = run["path"].split("@")[0]  # GitHub may append `@<ref>`
        if workflow in workflows and (run["conclusion"] == GREEN_CONCLUSION or run["conclusion"] in RED_CONCLUSIONS):
            deciding.setdefault(workflow, run)
    return [run["html_url"] for run in deciding.values() if run["conclusion"] in RED_CONCLUSIONS]


def base_blockers(base: str, tier: str, behind_by: int, red: List[str], conflicts: List[str]) -> List[str]:
    """A PR merges from behind its base unless a break is expensive: it is R0, or the base's CI is already red.

    `red` holds the URLs of the base's failing runs. A PR that contains a red base and passes CI shows it fixes it.
    """
    blockers = []
    if conflicts:
        blockers.append("branch conflicts with %s in %s; dispatch the builder to resolve it"
                        % (base, ", ".join(conflicts)))
    behind = "branch is %d commit(s) behind %s" % (behind_by, base)
    if behind_by and tier == SENSITIVE:
        blockers.append("%s, and an %s PR must contain current %s; merge it in and let CI re-run"
                        % (behind, SENSITIVE, base))
    if behind_by and red:
        blockers.append("%s, and CI on %s is red (%s); until it passes, only a PR that contains %s and passes CI may "
                        "merge" % (behind, base, ", ".join(red), base))
    return blockers


def unattested(label: str, posted: Standing) -> str:
    return ("the %s %s posted on %s has no guard attestation in the ledger (recorded before verdicts were tied to "
            "the dispatched session, or by another one); dispatch a fresh %s" % (label, posted.result, posted.sha[:8],
                                                                               label))


def hands_on_blockers(tier: str, test: Optional[Standing], without_test: bool,
                      posted_test: Optional[Standing]) -> List[str]:
    """An R0 PR merges only after a hands-on test that stands for its head passed, or, by `--without-test`, was
    blocked. `test` is the attested result, `posted_test` the one the PR's comments show."""
    result = test.result if test else None
    fresh_needed = [unattested("hands-on test", posted_test)] if posted_test and posted_test.result in GATE_RESULTS \
        and posted_test.result != result else []
    if without_test:
        if result == "blocked":
            return []
        return fresh_needed or ["--without-test is only for a blocked hands-on test; " + TEST_STATES[result]]
    if tier != SENSITIVE or result == "pass":
        return []
    if fresh_needed:
        return fresh_needed
    if result == "blocked":
        return [TEST_STATES[result] + "; `suede merge --without-test` merges without it"]
    return [TEST_STATES[result]]


class Recorded(NamedTuple):
    """What Suede's own records say about a PR, beyond its files and body."""
    task: str
    dispatched: Optional[str]  # the most severe tier its task was dispatched at, from the ledger
    raised: bool  # a reviewer marked it R0


def merge_tier(files: List[str], contract: Optional[dict], body: str, recorded: Recorded) -> str:
    if recorded.raised:
        return SENSITIVE
    return most_severe(tier_floor(files, contract), declared_tier(body), recorded.dispatched)


def switch_date(contract: dict) -> Optional[datetime.date]:
    """The date the owner set from which R1 PRs merge automatically, or None when it is not a date."""
    try:
        return datetime.date.fromisoformat(str(contract.get("standard_automerge_since")))
    except ValueError:
        return None


def standard_hold(start: datetime.date, today: datetime.date, merges: List[Tuple[Id, str, datetime.date]],
                  reverted: List[Id], fixes: Dict[Id, str]) -> Optional[str]:
    """Why R1 does not merge automatically today in a repo switched on from `start`, or None when it does.

    `merges` are the automatic R1 merges: each PR's id, how a person reads that, and the day it merged. One of them
    merged on or after `start` and then reverted, or named by a task's `--fixes`, suspends R1 until the owner moves the
    date past it.
    """
    if start > today:
        return ("`standard_automerge_since` in suede.json is %s, a future date; R1 merges automatically from that "
                "day on" % start.isoformat())
    for ident, shown, day in merges:
        if day < start:
            continue
        if ident in reverted:
            return "suspended since %s was reverted; move `standard_automerge_since` to resume" % shown
        if ident in fixes:
            return ("suspended since task `%s` was dispatched with `--fixes %s`; move `standard_automerge_since` to "
                    "resume" % (fixes[ident], shown.lstrip("#")))
    return None


def automerge_blockers(pr: dict, files: List[str], contract: Optional[dict], recorded: Recorded,
                       held: Optional[str]) -> List[str]:
    """What keeps the PR from merging without the user: R2 always may; R1 only in a repo the owner switched on,
    unless `held` says why it does not today."""
    contract = contract or {}
    floor, declared = tier_floor(files, contract), declared_tier(pr.get("body", ""))
    standard = switch_date(contract) is not None and not held
    ceiling, allowed, merges = ((STANDARD, "R2 or R1", "R2 and R1 merge") if standard
                                else (ROUTINE, ROUTINE, ROUTINE + " merges"))
    blockers = []
    if not contract.get("ci_trusted"):
        blockers.append("this repo is not marked `ci_trusted` in suede.json")
    if "standard_automerge_since" in contract and switch_date(contract) is None:
        blockers.append("`standard_automerge_since` in suede.json is %s, not a YYYY-MM-DD date"
                        % json.dumps(contract["standard_automerge_since"]))
    if held and most_severe(floor, declared, recorded.dispatched) == STANDARD:
        blockers.append(held)
    if RISK[floor] > RISK[ceiling]:
        blockers.append("changed files put this at %s; only %s without the user" % (floor, merges))
    if declared is None or RISK[declared] > RISK[ceiling]:
        blockers.append("PR is declared %s, not %s" % (declared or "without a tier", allowed))
    if recorded.dispatched and RISK[recorded.dispatched] > max(RISK[ceiling], RISK[most_severe(floor, declared)]):
        blockers.append("task `%s` was dispatched as %s; only %s without the user"
                        % (recorded.task, recorded.dispatched, merges))
    if standard and not recorded.dispatched and most_severe(floor, declared) == STANDARD:
        blockers.append("no dispatch of task `%s` is in the ledger, so nothing confirms it is %s"
                        % (recorded.task, STANDARD))
    if recorded.raised:
        blockers.append("raised to R0 by review; the user merges it, after a hands-on test")
    return blockers
