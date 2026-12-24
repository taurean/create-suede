# Missed test targets

## The full suite in 10 s, or 15 s at most

Missed, not proven impossible. CI allows 180 s for now, and the goal to work toward is 45 s. Last tried on 2026-12-16 with Claude Opus 5.5.

The limit allows for a slow machine. Four CI runs of nearly the same code took 31.9, 29.2, 48.9 and 51.2 s, and on 2026-12-21, with more tests, CI took 53, 64, 75, 80 and 85 s. The old limit, 62 s, failed a correct change by chance. So could the one after it, 120 s, which covered both suites one after the other: in #102 they took 123.47 s. Since then the JavaScript tests have a job of their own on GitHub, and the owner set 180 s.

CI's machine has 2 cores, and its speed varies: the same tests one after the other took 32 s on one machine and 45 s on another. Compare times only within one row.

| Step | CI time on one machine |
|---|---|
| One process per test file, 2 at once | 45.5 s serially; 29.3, 29.6 and 33.6 s in parallel |
| The same, 3 and 4 at once | 27.8 and 27.2 s; 65 and 116 tests over 250 ms, against 13 to 35 with 2 at once |
| Remember where git said a repository is | 23.3 s before, 20.1 s after |
| That, and read commits from files instead of asking git (not kept: it saved under 1 s) | 20.0 and 19.7 s |
| Time tests over a limit again, one file at a time | adds 4.5 s for 22 tests, 6.8 s for 33 |

As it stands: 35.3 s on one machine, with 22 tests timed again. On another, 34.2 s with none timed again, where 48.5 s was the serial time.

### Where the time goes

Starting processes. A run started about 10,360 of them, 5,230 of which were `git rev-parse`. Remembering the repository's place removes most of 3,460. CI spent more time in the system (25.5 s) than in the tests' own code (21.8 s) in one parallel run.

Splitting cannot close the gap alone: half of 48.5 s is 24 s. The suite must do less, or have more cores.

More cores help up to a point. On a 10-core Mac, where starting a process is far slower, the suite took 71 s with 4 at once, 43 s with 8 and 42 s with 10. The longest file then sets the time.

### Try next

1. Let `plugin/scripts/suede/lib.py` remember where a repository is, as the tests now do for themselves. The real hooks start those processes too.
2. Give CI a machine with more cores, and split the longest test files.

## One test in 250 ms, and all slow tests in 3 s, on a slow CI machine

Missed, not proven impossible. CI allows 500 ms and 5 s for now. Last tried on 2026-12-16 with Claude Opus 5.5.

The limits allow for a slow machine. On c0184c5, with all 811 tests passing, one put 49 tests not tagged slow over 250 ms, the worst at 0.39 s, and the slow tests at 3.23 s together. On faster machines, nearly the same code had slow tests of 2.32 and 2.58 s together.

None of them was timed again, because more than 60 tests were over a limit, counting every slow one. The whole machine was slow, not one test.
