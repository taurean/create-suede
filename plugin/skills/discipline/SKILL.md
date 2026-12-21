---
name: discipline
description: Code-level rules for Suede builders and reviewers on fallbacks, bugs, failure messages, dead code, and implicit contracts. Load before building or reviewing a code change.
---

Each rule has a name. A review finding or note ends with that name in parentheses. Every rule below fails review unless it says it is a note.

## Fallbacks

A fallback is any default, catch, retry, or guard. Failing loudly is the default.

- `unnamed-condition`: Every fallback handles a real condition that you can name. If you cannot name the condition, remove the fallback.
- `generic-handler`: The handler is correct for its condition. It is not a generic way to continue.
- `silent-catch`: If continuing is wrong for an error, the catch does not log the error and continue.
- `retry-on-deterministic`: Do not retry a deterministic operation.
- `impossible-branch`: If the types say a state cannot occur, do not write a branch for it. Fix the types instead.
- `unbacked-fallback`: Every fallback has a scenario or a test behind it. A fallback with neither is a missing scenario or code that should not exist.
- `missed-condition`: If the builder finds a real failure condition that the brief missed, the builder adds a test for it. Then the builder handles the condition. The builder records this as a decision in agent context.

## Bugs

- `no-reproduction`: A fix starts with a reproduction of the reported symptom. If the bug does not reproduce, that is stop reason 3. End without a fix. State what you tried. Do not write a speculative fix.
- `fix-before-test`: Write the reproduction as a failing test before you write the fix. The Verified section records the test failing before the fix and passing after it.
- `symptom-fix`: The fix addresses the cause, not the symptom.
- `unchecked-path`: If the bug affected several paths, check each path against the reproduction. Check one path at a time.

## Failure messages

- `vague-failure`: An assertion or error message says what was expected and what happened. It gives enough to find the cause. Write a custom message only where the framework's default output is useless, such as a bare true/false assertion or a custom error.
- `mechanism-test-name`: A test name describes the behavior, not the mechanism.
- `unlocated-error`: An error that the code throws names the operation and the input that failed. It leaves out secrets and whole objects. A miss is a note, not a failure. If a secret leaks, the PR fails.

## Dead code

- `orphaned-code`: If this change makes code unreachable, unused, or obsolete, delete that code in the same PR. This includes unused exports, unreachable branches, config for removed features, and tests for deleted behavior. Delete only what this change orphaned. Note dead code that was already there. Do not remove it. A miss is a note.
- `commented-out-code`: Never comment out code. A miss is a note.
- `unnamed-deprecation`: If a deprecation stays in place, give it a one-line comment. The comment names the consumer that still depends on it. A miss is a note.

## Implicit contracts

An implicit contract is something load-bearing that is not declared. Examples are an ordering dependency, a value hard-coded in several places, and one module relying on another module's internals.

- `contract-below-bar`: Record an implicit contract only if it broke the change or would have. Nothing asks for a list.
- `structural-contract`: If the implicit contract is structural, the builder adds one line to the repository's `CLAUDE.md`. That line is its own commit in the same PR.
- `incidental-contract`: If the implicit contract is incidental, record it in the brief's Context or the PR's agent context. The planner writes the brief. The builder writes the agent context.
- `premature-contract`: Make an implicit contract explicit only when the task already depends on it. A type, an assertion, or a named constant makes it explicit. Otherwise, only record it.
