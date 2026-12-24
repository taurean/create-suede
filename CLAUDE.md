# CLAUDE.md — create-suede

## What this is

create-suede is Suede's command line, and the way to start a project from its
template, [suede](https://github.com/taurean/suede). It ships two binaries:

- `create-suede`, run as `pnpm create suede`, scaffolds a new project from
  the template's latest tag.
- `suede` runs a person's day: `src/commands.ts` lists its commands. It hands
  every other command to Suede's own program, described under "Suede's own
  files" below: `setup`, `update` and `lock` to the package's `bin/suede`, the
  rest to the root-owned locked copy that they make.

The two programs share the work by what is at stake. The Python in the locked
copy does whatever Claude may run, and whatever reads `~/.suede`, deletes,
closes or merges. It takes complete arguments and never asks.
Claude's sandbox lets every command of it out, so each one refuses by itself
what Claude may not do (`person_only`, `needs_a_yes`). The TypeScript asks,
shows, moves the terminal and builds a person's worktree. Its menus get their
data from `suede list --json`.

Other projects depend on this tool, and the README is the user-facing contract
for every command. A change in behaviour is a change to that contract: update
the README with it.

## Stack

Node 22 or later, TypeScript, pnpm. The one runtime dependency is
`@clack/prompts`.

| Command      | What it does                                     |
| ------------ | ------------------------------------------------ |
| `pnpm lint`  | Prettier check over the whole repo, Markdown too |
| `pnpm check` | `tsc` type check                                 |
| `pnpm test`  | Vitest, single run                               |
| `pnpm build` | tsdown bundles `src/bin/*.ts` to `dist/*.mjs`    |

CI runs these four on every pull request and on `main`. `pnpm format` fixes
lint failures.

`python3 tests/run.py` runs the tests of Suede's own files, described under
"Suede's own files" below. On GitHub `suede-ci` runs the two suites at the same
time, in the jobs `checks` and `javascript`. Everywhere else `test_all` in
`suede.json` runs both, one after the other.

Aim for 45 s for both suites together in CI. The 180 s in `suede.json`, which
the owner set on 2026-12-23, is only
the ceiling that fails the check, never the target: a raised ceiling with no
goal fails the same way again later. A change that slows the suites says by how
much in the PR's Verified.

Claude's sandbox denies files named `.env` and `.dev.vars`, and has no
pseudo-terminals. So the test in `env-files`, and the one in `projects` that
pipes text in at a terminal, fail when run directly there.
`/usr/local/suede/bin/suede check` runs the scoped tests outside it.

## Layout

- `src/bin/create-suede.ts` and `src/bin/suede.ts` are the two entry points.
  Everything else in `src/` is a flat set of modules, with tests beside them as
  `*.test.ts`.
- `scripts/` holds what only this repository runs. It is not published.
- `dist/` is build output. It is published with Suede's own files
  (`package.json#files`). `src/pack.ts` runs last in `prepack`: it stops when a
  file that git does not track would ship, and writes `dist/suede-files.json`,
  the list `suede update` copies by.
- `package.json#suede` records which suede tag this repo's own setup came from
  (`from`) and its version scheme (`versioning`). The `suede` commands read
  this same field in the projects they manage.
- The two bin entry files read the arguments, the working directory and the
  environment, and pass them to each command's `run*` as values: a `Context`
  (`src/context.ts`), the words and the flags. The one exception is
  `runVersion()`, which reads `process.argv[1]` and the working directory
  itself. Helpers take them as arguments. They may read the platform, the home
  directory, and what the terminal supports.
- A command that needs an answer asks through `src/ask.ts`, which stops and
  names what is missing where nobody can answer.

## Suede's own files

`bin/`, `machine/`, `plugin/`, `policy/`, `templates/`, `tests/`,
`.claude-plugin/marketplace.json` and `IMPOSSIBLE.md` are the code behind the
other `suede`: the one at `/usr/local/suede/bin/suede` that runs tasks and guards
sessions. This repository is its only home, so change it here. All but `tests/`
and `IMPOSSIBLE.md` ship in the npm package.

- The package and this repository are public. Never put a private project's name,
  a home path or a quote from a brief in a file, a commit or a pull request.
  `src/pack.test.ts` looks for some of that in the package, not for all of it.
- `templates/at-home/` holds what `setup` puts in a person's `~/Developer/@home`.
  npm drops files named `.gitignore`, so the starter is called `gitignore`.
- Whatever leaves a person's Mac goes through `send` in
  `plugin/scripts/suede/backup.py`, which asks GitHub whether the repository is
  still private and pushes to the address in that answer. Add no other push.
- Never run `./bin/suede` from here with `init`, `dispatch`, `night` or `merge`,
  nor `suede setup` or `suede update` without `--root`. They act on the real
  `~/.claude`, `~/.suede` and projects. For any other command except `--help`,
  set `SUEDE_STATE_DIR` and `SUEDE_PROJECTS` to scratch paths.
- `plugin/scripts/suede/host.py` is what the commands ask about issues, pull
  requests and CI. `host_choice.py` says which host a project is on, by the same
  rule as `src/host.ts`. Only `github.py` and `src/remote.ts` know GitHub: `gh`,
  its answers, its links and the form of its ids. Only `tangled.py`,
  `tangled_client.py` and `src/tangled-remote.ts` know Tangled in the same way,
  besides the guard's rules and `tangled_login.py`. Only `git_access.py` beside the
  first and `src/git-access.ts` run a git command that talks to a remote. A
  change to one of a pair belongs in the other too. `backup.py` has its own of
  both.
- `identity.py` says who acts: Suede's account where `SUEDE_ACTS_AS=suede`, which
  the machine's Claude settings set for every session, and the person everywhere
  else. Neither may ever fall back to the other's login or key. No command but
  `suede move` writes to a project's `.git/config`: `suede start` keeps a branch's
  issue in `.git/suede-issues/`, which `worktrees.py` reads.
- `tangled_client.py` sends every request to Tangled's services through `send`, which
  tests replace with `tests/stand-ins/tangled-services`. `tangled_session.py` signs in
  and keeps the logins in `~/.suede/tangled-logins`, which no command may print and
  Claude may not read. `tangled_stream.py` reads the logs of CI, which come over a
  WebSocket. Nothing starts the `tangled` program.
- `on_tangled.py` is what `src/tangled-remote.ts` asks, through the hidden
  `suede on-tangled`, because only the locked copy may read a person's logins. A
  repository whose visibility is not known counts as private.
- `python3 tests/live_tangled.py` checks the client against the real Tangled with real
  accounts, from the sign-ins to a merge. Only the owner runs it. With the stand-in's path in
  `SUEDE_STAND_IN_FOR_TANGLED` and a scratch `HOME`, anyone may.
- `delegation.py` writes the prompt for every goal that `suede delegate` hands over, with
  the standing text in `templates/delegate.md`. `src/delegate.ts` asks the person and gets
  the prompt from `suede delegate --json`.
- `agents.py` is the only file that asks `claude` which sessions are open, or ends one.
  It ends only a background session that Suede's record ties to the task and role, or
  to the night. What a person opened in a terminal is not one.
- `suede move` is in `src/move-*.ts`, with `moving.py` for what only the locked copy
  may do. It keeps no record: the remotes say how far a move got, so `origin` changes
  last. The person pushes, never Suede, and nothing is ever pushed to GitHub.
- `node src/hands-on.ts` sets up a scratch Mac with the built package, both accounts
  signed in and projects to try things on, and prints how to use it.
- To see a command work, put `tests/stand-ins` first on `PATH` and use `--root`.
  `tests/stand-ins/terminal --help` runs one in a simulated terminal and prints
  each screen; `tests/stand-ins/gh` stands in for GitHub and
  `tests/stand-ins/tangled-services` for Tangled, with `tests/stand-ins/ssh` for its keys.
  `tests/stand-ins/npm` and `tests/stand-ins/mise` stand in for npm's website and for mise.
- To see a change to `setup`, `update`, `lock`, `install` or `doctor` work, run
  `npm pack`, install the tarball with `npm install -g --prefix <scratch>`, and
  run its `suede --root <scratch folder> setup --no-backup`. For the backup, put
  `tests/stand-ins` first on `PATH`; `tests/stand-ins/gh --help` says how it
  stands in for GitHub. Never let a trial reach the real `gh`.
- `.suede/test-scoped.py` sends each changed file to the suite that covers it.
  A new top-level folder of Suede's own files goes in its list and in
  `.prettierignore`.

## Versions and publishing

- Versions follow [semver](https://semver.org), because other projects depend
  on this tool and a version has to say whether an upgrade is safe. The newest
  tag holds the version. `package.json` on `main` stays behind it: a release does
  not change it, and neither does a branch.
- `suede publish create-suede` does a whole release: it tags `origin/main`, with
  the version in one commit on top, and runs `commands.publish` of `suede.json`
  in a clone of the tag.
- That command is the script `put-out` in `package.json`, in `scripts/put-out.ts`.
  It packs the clone, publishes to npm, waits until npm shows the version,
  installs it with whatever installed `suede` here, and runs its `suede update`.
  It looks first at what is done, so that a second run goes on. The clone has no
  dependencies yet, so the script uses only what Node.js brings.
- Publishing to npm is done by the human, never by an agent. It cannot be
  undone: a published version number can never be used again. Never run `put-out`
  without the stand-in: `tests/stand-ins/npm --help` says how to use it.
- An R0 pull request merges to `main` only with the owner's yes. R1 and R2 pull
  requests may merge with `suede automerge`, once CI and a fresh review pass.

## Verifying a change

Passing tests are not enough. For a change to a command:

1. Run `pnpm lint`, `pnpm check`, `pnpm test`, and `pnpm build`.
2. Run the changed command from `dist/` against a scratch directory, and see it
   do the thing.

A verification run never points at a real project or at a real
`~/Developer/<name>` path unless the human says so. The commands create
worktrees, branches, and files, and some push to remotes.
