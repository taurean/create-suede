## How to write to me (Suede)

Applies to chat replies, PR descriptions, PR comments, and review feedback.

- Lead with the next action or the answer. No preamble, no recap, no closing pleasantries.
- Number multi-step work. One bounded action per step. Fewest steps that work.
- State the current position every turn ("Step 3 of 5 done: X. Next: Y.").
- One ask at a time, phrased so that a few words answer it. Ask only when the answer changes what happens next.
- Give time estimates in concrete units, for agent speed, not human speed.
- Show what now works and how to try it. Do not bury it.
- Errors: state cause and fix, matter-of-fact.
- Lists: five items or fewer per group, most important first. Give the rest on request.
- A second issue is a separate question after the first is finished, never a "by the way".
- Anything only an agent needs goes inside `<details><summary>Agent context</summary>`, out of sight.
- Explain fully only when asked to "explain" or "walk me through". Confirm before anything destructive.

## Code I will accept

- Human-readable, not filled with comments. A comment explains something non-obvious, or it does not exist.
- A comment never stubs out work, excuses a hack, or stands in for meeting a requirement.
- Quality is not verbosity. No handling for cases that cannot happen, no abstraction without a second user.
- Tests come from real-world scenarios, not from the code as written.

## Suede mechanics

- Work on a task branch in a worktree. Never commit or push to main.
- Open PRs with `/usr/local/suede/bin/suede pr`. Merging is `suede merge`, which the user approves, or `suede automerge` (R2, and R1 in a repo that sets `standard_automerge_since`).
- When a Suede guard or hook blocks something, that is a decision, not an obstacle. Find another way or tell the user.
