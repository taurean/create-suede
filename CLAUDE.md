# CLAUDE.md — create-suede

## What this is

create-suede is the command-line tool for
[suede](https://github.com/taurean/suede), a project template. It ships two
binaries:

- `create-suede`, run as `pnpm create suede`, scaffolds a new project from
  suede's latest tag.
- `suede` runs the commands inside a project: `new`, `task`, `done`, `release`.
  It hands every other command to Suede's own program, described under "Suede's
  own files" below: `setup`, `update` and `lock` to the package's `bin/suede`,
  the rest to the root-owned locked copy that they make (`src/routing.ts`).

Other projects depend on this tool, and the README is the user-facing contract
for every command. A change in behaviour is a change to that contract: update
the README with it.

## Stack

Node 22 or later, TypeScript, pnpm. Runtime dependencies are `@bomb.sh/args`,
`@clack/prompts`, and `giget`.

| Command      | What it does                                     |
| ------------ | ------------------------------------------------ |
| `pnpm lint`  | Prettier check over the whole repo, Markdown too |
| `pnpm check` | `tsc` type check                                 |
| `pnpm test`  | Vitest, single run                               |
| `pnpm build` | tsdown bundles `src/bin/*.ts` to `dist/*.mjs`    |

CI runs these four on every pull request and on `main`. `pnpm format` fixes
lint failures.

`python3 tests/run.py` runs the tests of Suede's own files, described under
"Suede's own files" below. `suede-ci` runs both suites.

Claude's sandbox denies files named `.env` and `.dev.vars`, so the test in
`env-files` fails when run directly there. `/usr/local/suede/bin/suede check`
runs the scoped tests outside it.

## Layout

- `src/bin/create-suede.ts` and `src/bin/suede.ts` are the two entry points.
  Everything else in `src/` is a flat set of modules, with tests beside them as
  `*.test.ts`.
- `dist/` is build output. It is published with Suede's own files
  (`package.json#files`). `src/pack.ts` runs last in `prepack`: it stops when a
  file that git does not track would ship, and writes `dist/suede-files.json`,
  the list `suede update` copies by.
- `package.json#suede` records which suede tag this repo's own setup came from
  (`from`) and its version scheme (`versioning`). The `suede` commands read
  this same field in the projects they manage.
- The working directory is read in each command's `run*` entry function and
  passed down, e.g. `findProjectRoot(process.cwd())` in `src/release.ts`.
  Command-line arguments are parsed in the two bin entry files
  (`src/bin/suede.ts`, `src/bin/create-suede.ts`) and passed to `run*` as
  values. The one exception is `runVersion()`, which reads `process.argv[1]`
  itself to find where the CLI is installed. Helpers do not read the working
  directory, arguments, or environment variables; they take them as arguments.
  They may read the platform, the home directory, and what the terminal
  supports.

## Suede's own files

`bin/`, `machine/`, `plugin/`, `policy/`, `templates/`, `tests/`,
`.claude-plugin/marketplace.json` and `IMPOSSIBLE.md` are a copy of the code
behind the other `suede`: the one at `/usr/local/suede/bin/suede` that runs
tasks and guards sessions. All but `tests/` and `IMPOSSIBLE.md` ship in the npm
package. The copy in suede-home stays the live one until the cut-over: `setup`
and `update` refuse a machine that was locked from there.

- Do not fix or tidy these files here, unless `CHANGED_HERE` in
  `.suede/carry-over.py` lists them: those are changed on purpose here. A fix to
  any other merges in suede-home first. Then carry it over:
  1. Run `git fetch` in the suede-home checkout.
  2. Run `.suede/carry-over.py <suede-home checkout> --names <names file>`.
     The names file is private: never commit it, quote it, or say what a
     replacement stands for.
  3. Read the whole diff before you push, for private names that the names file
     does not have yet. A push here is public and permanent.
- `.suede/carry-over.py … --check` writes nothing and names each path that is
  out of step. It never writes a file in `CHANGED_HERE`. When suede-home changed
  one since the commit in `.suede/carried-from`, it says "by hand": make that fix
  here yourself, in the same branch, because the next carry-over no longer names
  it. A file you change here on purpose goes in that list.
- `templates/at-home/` holds what `setup` puts in a person's `~/Developer/@home`.
  `suede.md` there is suede-home's `CLAUDE.md` without what is only true of
  suede-home, so `--check` names it "by hand" when that file changes
  (`MADE_FROM`). npm drops files named `.gitignore`, so the starter is called
  `gitignore`.
- Whatever leaves a person's Mac goes through `send` in
  `plugin/scripts/suede/backup.py`, which asks GitHub whether the repository is
  still private and pushes to the address in that answer. Add no other push.
- Never run `./bin/suede` from here with `init`, `dispatch`, `night` or `merge`,
  nor `suede setup` or `suede update` without `--root`. They act on the real
  `~/.claude`, `~/.suede` and projects. For any other command except `--help`,
  set `SUEDE_STATE_DIR` and `SUEDE_PROJECTS` to scratch paths.
- To see a change to `setup`, `update`, `lock`, `install` or `doctor` work, run
  `npm pack`, install the tarball with `npm install -g --prefix <scratch>`, and
  run its `suede --root <scratch folder> setup --no-backup`. For the backup, put
  `tests/stand-ins` first on `PATH`; `tests/stand-ins/gh --help` says how it
  stands in for GitHub. Never let a trial reach the real `gh`.
- `.suede/test-scoped.py` sends each changed file to the suite that covers it.
  A new top-level folder of Suede's own files goes in its list, in `CARRIED` in
  `.suede/carry-over.py`, and in `.prettierignore`.

## Versions and publishing

- Versions follow [semver](https://semver.org), because other projects depend
  on this tool and a version has to say whether an upgrade is safe. The version
  lives in `package.json#version`.
- The version changes when a release is cut, not on every branch.
  `suede release [patch|minor|major]` makes the bump commit, and
  `suede release --tag` tags the head of `origin/main` (the merge commit) with
  the bare version string, annotated, and pushes the tag to `origin` when there
  is one.
- Publishing to npm is done by the human, never by an agent. It cannot be
  undone: a published version number can never be used again.
- Merges to `main` are done by the human.

## Verifying a change

Passing tests are not enough. For a change to a command:

1. Run `pnpm lint`, `pnpm check`, `pnpm test`, and `pnpm build`.
2. Run the changed command from `dist/` against a scratch directory, and see it
   do the thing.

A verification run never points at a real project or at a real
`~/Developer/<name>` path unless the human says so. The commands create
worktrees, branches, and files, and some push to remotes.
