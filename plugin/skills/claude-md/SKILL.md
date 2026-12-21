---
name: claude-md
description: How to write or revise a project's CLAUDE.md in the Suede workflow so it holds only what an agent cannot infer from the code. Load when creating, updating, or reviewing a CLAUDE.md.
---

A CLAUDE.md is loaded into every session in that project, so every line costs tokens on every task and competes for attention with the task itself. The test for each line: would a capable agent, reading the repository for two minutes, get this wrong without it?

## Belongs

- Commands that are not discoverable or that have a trap: the one test command that needs a flag, the build that must run before the linter.
- Decisions that look wrong but are deliberate, with the reason: "prices are integer cents; floats caused a billing bug".
- Boundaries: directories that are generated, vendored, or owned by another system and must not be edited.
- Domain words that mean something specific here.
- Where the non-obvious thing lives when the name does not say.

## Does not belong

- Anything the code, the package manifest, or the directory tree already says: the stack, the folder layout, the list of scripts.
- General good practice. The agent already knows, and Suede's own rules cover it.
- History, changelogs, status, plans.
- Instructions that a linter, a test, or a hook could enforce instead. Enforce it there and delete the line.

## Shape

- Under 60 lines. If it is longer, move path-specific guidance to `.claude/rules/` with a `paths:` scope so it loads only when relevant.
- Short imperative lines with the reason attached. A rule without a reason gets applied where it should not be.
- No emphasis words. If a line needs shouting to be followed, it is the wrong line or in the wrong place.

## Revising

When an agent got something wrong in this project, ask first whether a check could catch it. Add a line only if not, and make it the specific fact that was missing. When a line has not mattered in a long while, delete it.
