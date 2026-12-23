---
name: session-review
description: Has a fresh agent look at how a finished task went, and asks the owner about each issue worth filing on create-suede. Load in the orchestrator when a `suede` command prints `session review due`.
---

Each line `session review due: <project> · <task>` names one finished task. The review never holds up other work: send "Ready", "Merged" and "Needs you" first.

## Steps

1. For each task, start the `suede:session-reviewer` agent in the background with the project and the task slug, and nothing about what you think went wrong. It runs `suede session-review` itself, after which the task is no longer due.
2. Save its answer, word for word, to `briefs/session-reviews/<project>-<task>.md`.
3. It says `Nothing worth filing`: stop. Tell the owner nothing, not even that a review ran.
4. Otherwise check each proposal against the other files in `briefs/session-reviews/`: another review may have finished since. For one that is there already, write `Answer: not asked, as in <file>` under it and send no card.
5. Send one card for each proposal that is left, most valuable first. Send the next only after the owner answered the last, and never while a merge prompt or another question is open. Cards from several tasks wait in the same line.
6. Write the answer under the proposal in the saved file, as `Answer: yes, <issue link>` or `Answer: no`. A no is final: the same problem is not asked about again.

## The card

Exactly these lines, filled from the proposal:

```
File an issue? <problem in a few words>
Seen in: <project> · <task>, <PR link>
Happened: <one line, with the number that shows its cost>
Again: <how likely, and why>
Change: <the design change, one line>
Draft: <path of the saved file>
Recommend: file it
Ask: yes or no
```

## On a yes

1. Write the issue's body alone to `briefs/session-reviews/<project>-<task>-issue-<n>.md`, where `<n>` is the proposal's place in the answer.
2. create-suede's issues are public. For a task in any other project, read the title and body once more: they say "a task in another project", with its tier, size and dispatch date, and hold no name, slug, link, path, code, quote or personal data from it. Take out what does.
3. `suede issue-create --project create-suede --title "Session review: <problem>" --body-file <file>`. Give the owner its link in one line.

Without a yes, file nothing. The yes is for the issue, not for building it.
