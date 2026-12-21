---
name: pr-writing
description: Format for PR descriptions, PR comments, and review feedback in the Suede workflow. Load before writing any of them; `suede pr` and `suede verdict` reject text that does not follow it.
---

The reader is one person who has just switched from something else and will switch away again. They must be able to act on the visible part alone. Agents reading later need more; that goes in a collapsed block the person never has to open.

## PR description

Exactly these three visible sections, in this order, 25 visible lines at most:

```
## What
Three lines at most: what changed and why it matters.

## Ask
The one thing you need from the reader, phrased so they can answer in a few words.
"None" if nothing is needed. Never more than one ask; pick the one that blocks.
On a stop, it opens with the stop reason, then the question, then a recommended default.

## Verified
The command that drove the behavior change, and what was observed.
Then the summary line of the test run and the build.
A bug fix: the reproduction test failing before the fix and passing after.
A pure refactor, docs, or inert config change: `no behavior change`, in one line, instead.
For anything visible, attach or link the screenshots.

<details><summary>Agent context</summary>

Every decision you made instead of stopping, with the alternative rejected; the file map; anything a future agent
needs to continue or review; implicit contracts that are incidental. Adjacent problems you noticed and did not fix.

</details>
```

## Comments and review feedback

Twelve visible lines at most. Lead with the conclusion or the request. Findings are numbered, most important first, five at most, each with `file:line`, what happens, and what to do; a verdict lists them on fail only. Notes come after the findings: a line `Notes:`, then up to five `- ` bullets, each `file:line`, what, and what to do. A note never fails a PR. Everything else goes in `<details><summary>Agent context</summary>`.

A finding is the plain sentence first, then the rule's name in parentheses:

```
1. `src/save.ts:40` catches the error and carries on, so a failed save looks like success. Rethrow it. (silent-catch)

Notes:
- `src/save.ts:12` renames `persist` and changes its retry in one commit. Split them next time. (mixed-commit)
```

## Wording

- Plain statements. No preamble, no thanks, no summary of what the reader just read.
- Name the thing: the file, the command, the number. Not "some issues" or "a few changes".
- If you are unsure, say what you are unsure about once, where it applies.
- An ask is a question with a default: "Merge? (CI green, review passed)" beats "Let me know what you think."

Check a draft before sending: `suede check-body <file>` for a PR, `suede check-body --comment <file>` for a comment.
