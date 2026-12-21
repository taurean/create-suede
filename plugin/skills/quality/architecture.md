# Code and ops architecture checks

Code:

- The change fits the structure already there. If it needs a new pattern, the old one is migrated or the reason is written in the PR.
- Each module has one reason to change, and its public surface is the smallest that serves its callers.
- Dependencies point one way. No cycle, no reach into another module's internals.
- State has one owner. Derived data is derived, not stored twice.
- Failure is handled where something useful can be done about it, and nowhere else. No catch that hides an error; no fallback that masks a bug.
- No abstraction, option, or extension point without a second real user today.

Data:

- Schema changes are backward compatible with the running code, or shipped in steps that are (add, backfill, switch, remove).
- Every migration has been run forward on realistic data, and there is a stated way back.

Ops:

- Configuration comes from the environment; secrets never live in the repository or in logs.
- The change can be rolled back by reverting the commit. If it cannot, that is stated in the PR and the task is R0.
- A failure in production would be noticed: there is a log line, metric, or check that changes when this breaks.
- CI stays fast and deterministic. A flaky or slow check added here is a defect.
- New infrastructure or a new service needs a reason the existing stack cannot serve.

Evidence to attach: for migrations, the output of the forward run; for anything else, nothing beyond the diff unless the reviewer asks.
