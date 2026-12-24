# Tests

Fast checks run often and the full suite runs rarely, so tests never hold up work and never get thinner to save time.

## When each check runs

| When | What |
|---|---|
| Every edit | lint of the edited file |
| A task is marked completed | scoped tests |
| A session stops | nothing while one of its subagents is still working; otherwise the full suite once, skipped when the files match the last pass, or match what `suede pr` last pushed and the project has `suede-ci.yml` |
| Every push, in CI | the full suite |
| A description edit, in CI | the full suite, as for a push |

`tests/acceptance.sh` never runs in CI. Run it for a change to `high_risk_paths` and after each `suede update`.

## Turns

Heavy test runs take turns on one machine, across all projects, so that each one gets every core. A turn covers `test_all` and `build` at a stop, scoped tests whose last recorded time is over 20 s or that have none, and a full `python3 tests/run.py`. Scoped tests that take seconds and `tests/run.py --changed` never wait.

- The wait has a limit: 180 s for `suede check` and `suede pr`, 600 s for the hooks and `tests/run.py`. Then the run starts anyway. A run that waited says so on stderr.
- Recorded times, the report and the limits below count the run, not the wait.
- The turn is a lock on `~/.suede/locks/test-turn.lock` that ends with its holder. What a run starts sees `SUEDE_TEST_TURN` and does not wait. Where the file cannot be opened, tests run without a turn.

## Limits

A project sets its limits under `budgets` in `suede.json`. `.suede/checks.py ci` enforces each one that is set; a project with no `budgets` has none.

| Key | Fails when |
|---|---|
| `test_all_seconds` | `test_all` takes longer |
| `min_tests` | the report has fewer tests |
| `test_seconds` | one test not marked slow takes longer |
| `slow_tests_seconds` | the tests marked slow take longer together |

`report` is the path of the JUnit XML file that `test_all` writes. Every limit except `test_all_seconds` reads it. A test is marked slow by `<property name="slow" value="true"/>` in its `<testcase>`. Git-ignore the file, or each run makes the hooks run the tests again.

`commands.list_tests` prints one test name per line for the checkout at `{tree}`. With it, CI prints the names that are on the base branch and not on the PR.

## Suede's own numbers

| Number | Target / limit | Enforced by |
|---|---|---|
| Full suite | 10 / 15 s, not met yet | `checks.py` in CI, at 180 s, and the 3 minutes of the JavaScript tests' own job; the goal until then is 45 s; `IMPOSSIBLE.md` says why |
| Test count | minimum, only goes up | `checks.py` in CI |
| One test not tagged slow | 50 / 250 ms, not met yet | `checks.py` in CI, at 500 ms twice in a row; `IMPOSSIBLE.md` says why |
| All slow tests together | 3 / 3 s, not met yet | `checks.py` in CI, at 5 s; `IMPOSSIBLE.md` says why |
| Loosening any of these | needs the user | R0 by `gate.py`, plus a required line in the PR's Ask |
| Lint per file | 0.5 / 2 s | nothing; policy only |
| Scoped tests | 2 / 5 s | nothing; policy only |
| CI job | 30 / 45 s | nothing; policy only |
| Removed or skipped tests | named in the PR | CI prints the names; the reviewer judges |

A test fails the 500 ms limit only when it is over it twice in a row: `tests/run.py` times it once more, with no other test running, and keeps the faster time. Tests running beside it slow a test down, and a CI machine can stall under any test. The tests marked slow are timed again in the same way when together they are over 5 s. When more than 60 tests are over a limit, none of them is timed again.

## Rules

- Limits only go down, and the minimum count only goes up. Raising a limit, lowering the minimum or removing a key is R0 and needs the user's explicit permission. The PR's `## Ask` states it as `Raises limit: <key> <old> -> <new>`, with `none` for a removed key.
- Never delete, skip or weaken a test to meet a limit. A removed test needs one line in the PR naming the test that still covers the behaviour.
- A test that starts a process, creates a repository or sleeps is tagged slow or uses a shared fixture. No test waits for a real timeout.
- A missed target needs proof in `IMPOSSIBLE.md`: what was tried, what failed and where the time goes. Try again when a new model ships.
