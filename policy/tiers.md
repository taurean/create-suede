# Risk tiers

The tier decides the model, the review depth, who approves the plan, and who merges. Pick it when planning. R0 is the most severe. `suede pr` recomputes a floor from the files that actually changed and raises the tier toward R0 if needed; nothing lowers it.

| | R0 sensitive | R1 standard | R2 routine |
|---|---|---|---|
| Plan | Opus planner drafts, **user approves** | size S: orchestrator writes the brief; M and L: Opus planner drafts, orchestrator approves | orchestrator writes the brief |
| Build | Opus, high effort | Opus | Sonnet |
| Review | fresh Fable session + CI, and the orchestrator reads the diff; then a fresh Sonnet tester, who has not seen the code, drives the brief's scenarios hands-on, and `suede merge` needs its pass on the head commit | fresh Opus session + CI; the reviewer drives the brief's main scenarios once per PR | fresh Sonnet session + CI |
| Merge | user approves the `suede merge` prompt that follows "Ready" | the same prompt; in a repo switched on with `standard_automerge_since`, `suede automerge`, no user | `suede automerge`, no user |
| Asks to the user | two: the plan, the PR | one: the PR | none |

## Choosing

**R0** if any of these is true:

- It touches auth, sessions, permissions, payments, secrets, or personal data.
- It changes a data model, a migration, or anything that rewrites stored data.
- It changes CI, deploy, infrastructure, or dependency major versions.
- It changes a public API or anything other systems depend on.
- It changes Suede's own safety floor (`machine/`, `plugin/scripts/suede/guard.py`, `gate.py`).
- It cannot be undone by reverting the commit.

**R2** only if all of these are true:

- Every changed file matches the repo's `auto_merge_paths` in `suede.json`.
- The repo is marked `ci_trusted`.
- Nothing a user sees or a system depends on changes behavior.

**R1** is everything else.

When unsure between two tiers, take the more severe one, the one closer to R0. Asking the user to confirm a tier is not a good use of their attention; choose.

## The programmatic floor

`gate.tier_floor` in `plugin/scripts/suede/gate.py`:

- Any changed file under the always-high-risk paths (`.github/`, `.tangled/`, `.claude/`, `.suede/`, `suede.json`, migrations, Terraform, Docker files) or the repo's `high_risk_paths` makes it R0.
- All changed files under `auto_merge_paths` makes it R2-eligible.
- Otherwise R1.

`suede automerge` refuses unless the floor is R2, the PR is declared R2, the repo is `ci_trusted`, CI is green on the head commit, the branch merges into main without a conflict, and a fresh-session review passed for that exact commit and is in the ledger, recorded by `suede verdict` from the review session `suede dispatch` started.

The branch must contain current main only when the PR is R0, raises included, or CI on main is red. Otherwise a PR that is behind main merges, under `suede merge` and `suede automerge` alike, in every repo. Main is red when, for any workflow file still on it, the newest push run that finished green or red is red; cancelled and unfinished runs are skipped.

## When R1 merges without the user

Only in a repo whose owner set `standard_automerge_since` in its `suede.json` to a date that has come. There `suede automerge` also admits R1: by the floor, by the PR's declared tier and by the tier its task was dispatched at, taking the most severe, with every R2 condition above. It refuses R1 while the repo is suspended: an automatic R1 merge on or after the date was reverted on main, or a task was dispatched with `--fixes` naming it. Only the owner lifts it, by moving the date past that merge, an R0 change to `suede.json`.

## What an unattended night may build

`suede night start` starts one session that works without the user until a deadline, and a keeper that starts a fresh one when it dies or falls silent. Only the newest may dispatch or merge, and the limits count for the night as a whole. `plugin/scripts/suede/night.py` bounds them, on top of every condition above: it builds only R1 and R2 of size S or M, and merges only with `suede automerge`. It builds in a project only when, in `suede.json` on origin's main:

- `ci_trusted` is true;
- `deploys_on_merge` is `false`. The owner sets it where merging to main deploys nothing, so that a revert undoes a merge fully. Missing means the project takes no part;
- for R1, `standard_automerge_since` is a date that has come.

It builds nothing while R1 merging is suspended there or CI on main is red. Each build is for one open issue that only the repo owner or Suede's own account wrote on, made before the night began and not picked on an earlier night, with a scorecard of five answers that are all `yes`; the owner wrote such an issue, or Suede filed it for them. After the deadline, work already started has two hours to finish.

## Raising and lowering

A reviewer raises a PR to R0 with `suede verdict … --raise`, on a pass or a fail, when the change lets a user of the product destroy or lose something, or cannot be undone by reverting the PR. The PR stays R0 on every later commit: it never merges automatically, and `suede merge` needs its hands-on test. The floor, a body marker or the dispatch tier raise a PR the same way. Nothing lowers a tier.

## Sizes

Used only for estimates. S: one or two files, under about 50 changed lines. M: several files in one area. L: cross-cutting. Estimates come from `suede estimate`, which uses the median of past builds from the same project, tier and size once three exist, then the same tier and size across projects, then the same size only. Builds under 2 minutes, fix rounds, increments and non-build roles never count.
