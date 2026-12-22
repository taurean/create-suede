# create-suede

Suede runs your day on your projects from one command: see what needs you, start work or hand it to Claude, finish it, and clean up.

```bash
npm install -g create-suede@latest
suede setup    # once per Mac
suede          # what needs you now
```

You never have to remember arguments: leave one out and `suede` asks with a menu. Escape or Ctrl-C leaves without changing anything.

To only start a project from the [suede template](https://github.com/taurean/suede), without setting Suede up: `pnpm create suede`.

## A day with Suede

```bash
suede                     # what needs you: PRs to merge, Claude tasks that stopped, failing checks, your own work
suede start pantry 42     # a worktree for issue 42, with env files and dependencies, and your terminal in it
suede test                # the quick tests
suede pr                  # test, push and open the pull request
suede merge               # merge it, close the issue, remove the worktree
suede notes pantry        # what has merged since the last release
```

`suede help` lists every command, `suede help <command>` explains one, and `suede help claude` lists the ones Claude uses.

### Tasks

| Command                                     | What it does                                                                               |
| ------------------------------------------- | ------------------------------------------------------------------------------------------ |
| `suede`                                     | Shows what needs you, most urgent first, and does the one you pick                         |
| `suede start [project] [issue or title]`    | Makes a worktree for an issue and moves your terminal there. A title files the issue first |
| `suede delegate [project] [issue or title]` | Opens Claude in `@home` with the project and the issue                                     |
| `suede issue [project] [title]`             | Files an issue, and leaves you where you are                                               |
| `suede go [project or home] [task]`         | Moves your terminal to a project, one of its tasks, or `@home`                             |
| `suede test [--all]`                        | Runs the project's quick tests; `--all` runs the slow ones too                             |
| `suede pr`                                  | Tests, pushes, and opens a pull request that closes the issue                              |
| `suede merge [project] [task]`              | Merges the pull request, closes the issue and removes the worktree                         |
| `suede close [project] [issue]`             | Closes an issue you will not finish, with its pull request and worktree                    |
| `suede prune [project]`                     | Removes worktrees whose work has merged                                                    |

**Starting.** A number or `#12` is an issue; any other text is the title of a new one. A single word that names no project is asked about before it becomes an issue. The worktree goes in `.claude/worktrees/<number>-<title>` of the main checkout, on a branch from the latest base branch on GitHub (`main`, unless the project's `suede.json` names another). Env files are the `.env`, `.env.*` and `.dev.vars` files at the top of the main checkout that git ignores; they are linked, so a secret you rotate is new everywhere. Dependencies are installed with the package manager whose lockfile is there. If the issue has a worktree already, `start` takes you there and adds what is missing, so it also finishes an install that was stopped. A task that Claude is working on is left alone.

**Moving your terminal.** No program can change the folder of the shell it runs in. So the first `start` or `go` asks whether to add one line to your zsh or bash startup file, which loads a small function that does. Say no and `suede` prints the `cd` command and copies it. `suede config terminal on` or `off` changes your mind; `off` removes exactly that line.

**Removing.** `prune` and `close` name what would be lost before they ask, and Enter removes nothing: uncommitted files, commits that are nowhere on GitHub, and ignored files such as an env file that is not a link. A worktree that someone works in is never removed, nor is a branch on GitHub. For each branch that goes, `suede` prints the command that brings it back. `prune --yes` removes only merged worktrees that hold nothing else, and `prune --dry-run` only says what it would remove. A squash merge counts as merged when the pull request had your last commit.

**Merging.** `merge` holds a pull request to its checks, and one that Claude built to its review as well. For work you did yourself without a review, it says so and asks.

### Projects

| Command                          | What it does                                                                       |
| -------------------------------- | ---------------------------------------------------------------------------------- |
| `suede list [--json]`            | Each project's version, open issues and work in progress                           |
| `suede new [name]`               | Creates a project from the template                                                |
| `suede clone [url]`              | Downloads a project to `~/Developer/<name>`, from a URL or from your GitHub        |
| `suede add [folder]`             | Puts a project you already have on your list                                       |
| `suede config [setting] [value]` | Changes the terminal, the backup, signed commits, or how a project's versions work |
| `suede remove [project]`         | Takes a project off your list. Its files stay                                      |

`suede new` asks for the name, a one-line purpose, how versions work and whether to create a GitHub repository. Then it copies the template's latest tag to `~/Developer/<name>`, installs, commits, adds the git hooks, and puts the project on your list. `pnpm create suede` does the same; without Suede set up on the Mac it leaves out the last two.

`suede add` offers Suede's own files (`suede.json`, the CI workflows, the git hooks and the pull request template) for a project you can push to, on a new branch. Hooks, workflows and templates you have already are kept and named.

### Releases

| Command                               | What it does                                           |
| ------------------------------------- | ------------------------------------------------------ |
| `suede notes [project]`               | One line for each change merged since the last release |
| `suede release [patch\|minor\|major]` | Commits the version bump on this branch                |
| `suede release --tag`                 | After the merge: tags main with its version            |

Versions follow the date (chronver: `2026.12.21`, then `2026.12.21.1`) or the size of the change (semver).

`suede release` runs on the branch you're about to merge, with a clean tree. It reads the scheme from `suede.versioning` (or infers it from the version for older projects). Chronver uses today's date, adding `.N` when a tag or `main` already used it; semver asks for patch, minor or major unless you pass one. It rewrites only the version fields in `package.json` and `package-lock.json`, commits them as `chore(release): cut <version>`, and doesn't push. It refuses on `main` or when the branch's last commit is already a release commit.

`suede release --tag` fetches `origin`, reads the version from `origin/main`'s `package.json`, creates an annotated tag on that commit, and pushes only the tag. It refuses when the tag already exists.

Run `release` inside a project made from the template. It works without the rest of Suede.

### What Claude may not do

A Claude session has its own commands. `start`, `go`, `delegate`, `clone`, `add`, `remove`, `config` and `close` are refused there, and so is a merge without a review. It may use `list`, `issue`, `notes`, `prune --dry-run` and `prune --yes`. A command that would have to ask where nobody can answer exits 1 and names what is missing.

### Rogue mode

`suede rogue-mode [claude arguments]` asks for your Mac password and starts one Claude session, in the current folder, without Suede's guard, sandbox, rules, plugin and instructions. Leaving the session ends it. Every other session stays guarded, also one that Claude starts from inside it, and so does the same conversation when you resume it with plain `claude --resume`. Claude cannot open it.

- **Still on:** rules that an administrator put in the managed settings, your own settings, plugins and `CLAUDE.md` text, Suede's auto-mode rules when you use auto mode, and CI and GitHub's rules.
- **Nothing merges there without your yes.** A merge written plainly, as the whole command, stops at Claude Code's prompt in every mode, bypass and auto too, and runs when you say yes: `gh pr merge 5 --repo a/b --squash`, with `--auto` as well, or `tangled pull merge 5`. Every other way to merge is refused, and the refusal names the plain command, which you can also paste into your own terminal: `suede merge`, `suede automerge`, a merge through `gh api` or `curl`, a merge with anything before or after it, a shell that gets its commands through a pipe, and a variable or substitution where the program or its subcommand stands. Reading is free: `gh pr list --search merge` and `gh api repos/a/b/pulls/5 --jq .mergeable` run. This reads the commands Claude runs, not the inside of a script file that it runs, and it does not stop a `git push` to `main`.
- Setup and update run the new policy helper before they replace anything, and stop when it does not answer. Should Claude still not start afterwards, they have printed the way back: the earlier version, or on a first setup one command that takes Suede's helper out of the managed settings and leaves every rule in them.
- **What Claude deletes, sends or publishes there may be permanent.** Suede does not hold it back.
- It starts in the asking mode, with bypass in the mode cycle. It sets `--settings` and `--append-system-prompt` itself and refuses yours.
- Suede's git hooks stand down for git that the session runs. A project with older copies of them needs `suede init <path> --hooks-only` once.
- `suede status` and `suede doctor` show each open session. The ledger in `~/.suede` records when each opened and closed.

If Claude ever refuses to start after an update, `suede update` has printed the command that goes back.

## Checking the version

```bash
suede --version          # or -v; create-suede --version prints the same
```

Prints this CLI's version, the latest `create-suede` on npm, and the template's latest tag. When the installed CLI is behind npm, it names the upgrade command for how it was installed: `volta install`, `pnpm add -g`, `mise upgrade`, or `npm install -g`. Inside a project made from the template it adds the tag the project came from and how far that is behind, in releases and in days. If npm or GitHub can't be reached, that line says so and the rest still prints, exiting 0.

## Suede on your machine

`suede setup` puts the rest of Suede in place: the guard that every Claude Code session runs behind, the plugin with its agents and skills, the settings for both, and the instructions for the session you run them all from. Everything but `new` and `release` needs it. `suede doctor` checks that it is in place, and says for each failure what clears it. A default mode that you changed yourself is a note, not a failure.

It needs macOS, Apple's Command Line Tools (`xcode-select --install`) and [Claude Code](https://claude.com/product/claude-code).

### Setting up

`suede setup` prints what it will add and asks one question: whether to back up `@home`. Then it asks for your Mac password once, because the guard belongs to root so that Claude cannot edit it. It sets up:

- the locked copy of Suede in `/usr/local/suede`;
- Claude Code's managed settings, which start the guard. Rules that someone else put there stay;
- your user settings and the plugin `suede@suede`. Auto mode becomes the default. What you had there stays, and what you change later stays too;
- your user memory (`~/.claude/CLAUDE.md`): your preferences and Suede's mechanics, in a marked block;
- `~/Developer/@home`, described below.

| Option                          | What it does                                                                      |
| ------------------------------- | --------------------------------------------------------------------------------- |
| `suede setup --backup [<name>]` | Backs up `@home` to a private GitHub repository, `at-home` unless you name it     |
| `suede setup --no-backup`       | No backup, or no more. Nothing on GitHub is deleted                               |
| `suede setup --sign-commits`    | Has Claude's commits signed as your git signs yours. Without it they are unsigned |

Run it again at any time to change an answer. If it is stopped half-way, the next `suede setup` or `suede update` finishes it and does not ask again.

### `@home`

`~/Developer/@home` is the folder you run Suede from: `cd ~/Developer/@home && claude`.

| File             | What it is                                                                          |
| ---------------- | ----------------------------------------------------------------------------------- |
| `CLAUDE.md`      | Your own instructions. Its first line, `@suede.md`, brings in Suede's               |
| `suede.md`       | Suede's instructions. Every update replaces it                                      |
| `preferences.md` | How Claude writes to you, and the code you accept. `suede update` passes changes on |
| `briefs/`        | What you asked for, one file per task                                               |
| `projects.json`  | Where your projects are on this Mac. Suede keeps it, and it is not backed up        |
| `.gitignore`     | What the backup leaves out                                                          |

Suede writes `suede.md` and adds lines that are missing from `.gitignore`. It changes nothing else you have there. If you edited `suede.md`, your version is kept beside it as `suede.edited.md`: move your changes to `CLAUDE.md`.

### Updating

```bash
npm install -g create-suede@latest && suede update
```

`suede update` prints the installed and the new version and everything that will change, and asks for your password only when the guard or its settings change. It also backs up what changed in `@home`, so run it when you want a backup now. When npm has a newer version, it prints the command that gets it.

It changes nothing when the package is incomplete, when the new guard fails its check, or when a file changed after the list was shown. If a run is stopped half-way, Claude stays guarded or blocked, and the next `suede update` finishes it. It refuses a package older than the installed version, unless you add `--allow-older`.

`setup` and `update` also refuse inside a Claude session, and on a machine whose locked copy does not say where it came from.

If your Suede was locked from a suede-home checkout, move the checkout out of `@home`, keep your own files there, and run `suede setup` once. It puts this package's guard and the plugin `suede@suede` in place, and then removes the old plugin `suede@suede-home` and its marketplace. Your files in `@home` and Suede's records in `~/.suede` stay as they are.

The commands above need the locked copy to be from the same version as the package, and say to run `suede update` when it is not. Without a locked copy, `suede` says to run `suede setup` and exits 1.

### The backup

The backup needs [`gh`](https://cli.github.com), signed in, and [`gitleaks`](https://github.com/gitleaks/gitleaks). Without them Suede is still set up, and says what to run; the next `suede update` then makes the backup.

- **It stays private.** Before every push Suede asks GitHub whether the repository is still private and still yours. If not, or if GitHub cannot be reached, nothing leaves your Mac. It never forces a push.
- **Secrets stay here.** `gitleaks` reads every change first. A file with a secret in it, a file named like one, and a file over 100 MB are held back and named; the rest is backed up. Nothing in `@home` can switch that off.
- **It has nothing to do with a git repository of your own in `@home`.** The backup's git data is in `~/.suede/backup.git`.

To restore it on a new Mac:

```bash
gh repo clone <account>/at-home ~/Developer/@home
suede setup --backup
```

The backup then goes on from there. Two Macs cannot share one: give the second its own with `suede setup --backup <other name>`.

To turn it off, run `suede setup --no-backup`. The repository stays on GitHub until you delete it.

### Trying it out

To try it without touching your machine, let a folder stand in for the disk:

```bash
suede --root /tmp/try-suede setup --no-backup
suede --root /tmp/try-suede doctor
```

The locked copy then goes to `/tmp/try-suede/usr/local/suede`, the managed settings to `/tmp/try-suede/Library`, and `/tmp/try-suede/home` is the home folder. It needs no password. The folder must be new, empty, or one that `--root` made before. It has no sign-in to GitHub, not even one from `GH_TOKEN`.

## Development

```bash
pnpm install
pnpm check   # tsc
pnpm lint    # prettier
pnpm test    # vitest
pnpm build   # tsdown -> dist/*.mjs
node dist/suede.mjs --help
```

Releases use semver. Packing or publishing builds first, via `prepack`, which then stops and names the file if one that git does not track would ship.
