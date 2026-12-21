# create-suede

Start a new project from [suede](https://github.com/taurean/suede).

```bash
pnpm create suede <name>
# or, installed globally (npm i -g create-suede):
suede new <name>
```

The name argument is optional; without it, the CLI asks. It asks every question before doing any work — a one-line purpose, the versioning scheme (chronver starts at today's date, semver at `0.1.0`), and, if `gh` is installed, whether to create a private or public GitHub repository — then runs the rest unattended. When it finishes, the `cd` command for the new project is on your clipboard.

## What it does

1. Checks that `git`, `node`, and `pnpm` are installed. It stops before asking anything if one is missing.
2. Resolves the latest suede chronver tag with `git ls-remote`, without cloning.
3. Downloads that tag's tarball into `~/Developer/<name>/main`. The tarball holds only suede's tracked files, so there is no `.git` history or `node_modules` to clean up.
4. Runs `git init` on `main`.
5. Sets `name`, `version`, `description`, and `"suede": { "from": "<tag>", "versioning": "<scheme>" }` in `package.json`, the matching root fields in `package-lock.json`, the Worker `name` in `wrangler.jsonc`, and the demo page's heading and tagline.
6. Runs `pnpm install`.
7. Commits the template files, staged by name. The commit message records the suede commit hash.
8. Creates the `chore/suede-kickoff` branch.
9. Creates the GitHub repository and pushes `main`, if you chose one.

Then open Claude Code in the new directory and run `/suede-kickoff`.

## Checking the version

```bash
suede --version          # or -v; create-suede --version prints the same
```

Prints this CLI's version, the latest `create-suede` on npm, and the latest suede tag (resolved the same way `suede new` resolves it). When the installed CLI is behind npm, it names the upgrade command for how it was installed: `volta install`, `pnpm add -g`, or `npm install -g`. Inside a suede project it adds the project's `suede.from` and how far it's behind the latest suede tag, two ways: releases behind (every newer tag, each `.N` cut counting as one) and days behind (the gap between the two tags' dates). The drift comes from the same `git ls-remote` as the latest tag, so it costs no extra call; when `suede.from` isn't a tag on suede, that row says why. If npm or GitHub can't be reached, that line says so and the rest still prints, exiting 0.

`~/Developer/<name>/` is a container: `main/` is the primary checkout, and task worktrees go beside it (`git worktree add ../<type>-<slug> -b <type>/<slug> origin/main`).

## Working in a project

Run these from the project's `main/` checkout or from any task worktree. `suede task` and `suede done` need only git, not `suede.from`: they run in any git repository with task worktrees beside the main checkout, suede project or not, and stop with an error outside a git repository. `suede release` still needs a suede project.

```bash
suede task feat/login   # new worktree at ../feat-login on branch feat/login, off the latest main
suede done              # remove worktrees whose branches are merged, then fast-forward main
suede release [level]   # commit the version bump on this branch (level: patch|minor|major, semver only)
suede release --tag     # after the merge: tag main's merge commit with its version and push the tag
```

`suede task` fetches `origin`, runs `git worktree add ../<type>-<slug> -b <type>/<slug> origin/main` (local `main` when there's no remote), symlinks the main checkout's env files into the new worktree, runs `pnpm install` there, and copies its `cd` command to your clipboard. It installs only with pnpm: when the main checkout has no `pnpm-lock.yaml` and no `packageManager` naming pnpm, it stops before creating anything.

The env files are the root-level `.env`, `.env.*` and `.dev.vars` files in the main checkout that git ignores and doesn't track; suede's `.gitignore` keeps `.env.example` and `.env.test` out of that. Each link is relative (`../main/.env`), so a secret rotated in `main/` reaches every worktree, and editing one in a worktree edits it in `main/`. Nothing git doesn't ignore is linked, so a link can't be committed by accident, and `suede done` removes the links with the worktree.

`suede done` fetches and prunes `origin`, then removes each task worktree whose branch has its own commits and is merged into `origin/main`, deleting the local branch with `git branch -D`, since the merged check against `origin/main` is what decides, not the branch's upstream. If one removal fails, it reports the error, carries on with the rest, and exits non-zero. It keeps a worktree with uncommitted changes, the one you're standing in, and any branch that hasn't moved since it was created. Then it fast-forwards `main/` when it's on `main` and clean. Merges are detected by ancestry, so squash-merged branches aren't recognised.

`suede release` runs on the branch you're about to merge, with a clean tree. It reads the scheme from `suede.versioning` (or infers it from the version for older projects). Chronver uses today's date, adding `.N` when a tag or `main` already used it; semver asks for patch, minor or major unless you pass one. It rewrites only the version fields in `package.json` and `package-lock.json`, commits them as `chore(release): cut <version>`, and doesn't push. It refuses on `main` or when the branch's last commit is already a release commit.

`suede release --tag` fetches `origin`, reads the version from `origin/main`'s `package.json`, creates an annotated tag on that commit, and pushes only the tag. It refuses when the tag already exists.

## Suede on your machine

The package also carries the rest of Suede: the guard that every Claude Code session runs behind, the plugin with its agents and skills, the settings for both, and the instructions for the session you run them all from. `new`, `task`, `done` and `release` need none of it.

```bash
npm install -g create-suede@latest
suede setup    # set Suede up on this Mac
suede doctor   # check that everything is in place
```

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

`setup` and `update` also refuse inside a Claude session, and on a machine whose locked copy came from a checkout and not from this package.

Every command that this README does not describe goes to the locked copy. Without one, `suede` says to run `suede setup` and exits 1.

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
