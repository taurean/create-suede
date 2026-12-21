# <task slug>

Tier: R0 | R1 | R2 · Size: S | M | L · Estimate: <from `suede estimate`>

## Approve

<R0 only: the five lines the user approves from. One sentence each; `none` is a valid value. Leave the section out of R1 and R2 briefs.>

- Changes: <what will be different for the user once this merges>
- Irreversible: <what cannot be undone by reverting the PR, or none>
- Not hands-on: <which scenarios the tester cannot drive and what stands in for them, or none>
- Estimate: <filled by the orchestrator from `suede estimate`>
- Recommend: <approve, or what to change first>

## Goal

<One or two sentences: the outcome, and who it is for.>

## Done means

<Checkable statements. Each one can be shown true with a command, a test, or a screenshot.>

- 

## Real-world scenarios

<What a person or system actually does, including the ways it goes wrong in practice. Tests are written from these, before the implementation. For a bug: the reported symptom and the steps that produce it.>
<R0 only, and only when any apply: end the list with one `Needs:` line naming outside hosts, local secrets, local data setup and signed-in state the tester needs, and end each scenario the tester cannot drive with `(not hands-on: <why>)`. A brief that needs nothing has neither.>

- 

## Out of scope

- 

## Evidence to return

- Summary line of the full test run and the build
- <Screenshots or an agent test flow, for anything a person will see>
- The PR link from `suede pr`

## Context

<Only what cannot be found in the repository in a couple of minutes: decisions already made, constraints, pointers to the files that matter.>
<Only when they apply, one line each: a hard-to-undo part and what the builder may and may not do to it; a refactor the task needs, which goes first in its own commits; an implicit contract that would break the change.>
