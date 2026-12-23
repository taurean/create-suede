---
name: retro
description: Suede's improvement loop. Reads the ledger of approval prompts, auto mode denials, estimates, and failures, and proposes at most three changes. Run from the orchestrator after a batch of tasks or when the same thing has gone wrong twice.
---

The goal is fewer interruptions for the user and fewer repeated mistakes, without loosening the safety floor. Most retros should end with zero or one change. Changing something every time is its own kind of noise.

## Steps

1. Run `suede ledger --days 14`. It prints prompts per session, the most frequent prompts and denials, tokens by project, estimated versus actual time per task, and per PR and per tier the minutes each stage took, review rounds with their findings, and follow-up fixes.
   When `briefs/session-reviews/` exists, read its files too. Each is about one task, and the retro stays the check for patterns across tasks. Do not repeat a proposal from there, whatever its answer was.
2. For each pattern that appears three or more times, or cost real time once, decide which kind it is:

| Pattern | Likely change |
|---|---|
| The same safe command keeps prompting | An entry in `autoMode.allow` or `autoMode.environment` in `machine/settings.user.json`, written as a plain sentence |
| Auto mode denied something that was fine | The same; check the wording with `claude auto-mode critique` |
| Auto mode allowed something it should not have | An `autoMode.soft_deny` entry, or a guard rule if it deletes for good, exposes a secret, or sends something outside |
| A worker made the same mistake in one project twice | A check in that project's lint or tests if possible; otherwise one line in its CLAUDE.md (use `suede:claude-md`) |
| A worker made the same mistake across projects | A line in the builder or reviewer agent, or a hook |
| Estimates are off for one tier and size | Nothing; the median corrects itself after three tasks. Note it only if the brief sizes are wrong |
| A hook is slow or noisy | Fix the project's command in its `suede.json` |

3. Propose at most three changes, most valuable first, each as: what, where, and the ledger line that justifies it. If nothing clears the bar, say "no change" and stop.
4. Changes to anything under `machine/`, `guard.py`, or `gate.py` are R0: they need the user's approval and a PR. After the merge, `suede merge` says whether install or lock is needed. Everything else follows the normal tiers.

## Do not

- Never propose allowing something only because it prompted often. Frequency is a reason to look, not a reason to allow.
- Never weaken a guard rule to unblock one task.
- Do not add guidance to a CLAUDE.md or an agent when a check could enforce it.
