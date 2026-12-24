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
suede delegate pantry     # hand Claude a goal: four short questions, and you see the issue before it is filed
suede start pantry 42     # a worktree for issue 42, with env files and dependencies, and your terminal in it
suede test                # the quick tests
suede pr                  # test, push and open the pull request
suede merge               # merge it, close the issue, remove the worktree
suede notes pantry        # what has merged since the last release
suede publish pantry      # release it and put it out
```

`suede help` lists every command, `suede help <command>` explains one, and `suede help claude` lists the ones Claude uses.

### Tasks

| Command                                    | What it does                                                                                  |
| ------------------------------------------ | --------------------------------------------------------------------------------------------- |
| `suede`                                    | Shows what needs you, most urgent first, and does the one you pick                            |
| `suede start [project] [issue or title]`   | Makes a worktree for an issue and moves your terminal there. A title files the issue first    |
| `suede delegate [project] [goal or issue]` | Asks for a goal and its context, and opens Claude in `@home` with them. `--from` takes a file |
| `suede issue [project] [title]`            | Files an issue, and leaves you where you are                                                  |
| `suede go [project or home] [task]`        | Moves your terminal to a project, one of its tasks, or `@home`                                |
| `suede test [--all]`                       | Runs the project's quick tests; `--all` runs the slow ones too                                |
| `suede pr`                                 | Tests, pushes, and opens a pull request that closes the issue                                 |
| `suede merge [project] [task]`             | Merges the pull request, closes the issue and removes the worktree                            |
| `suede close [project] [issue]`            | Closes an issue you will not finish, with its pull request and worktree                       |
| `suede prune [project]`                    | Removes worktrees whose work has merged                                                       |

**Starting.** A number, `#12` or an issue's link is an issue, and so is the key that Tangled can give one instead of a number, such as `3lzqk22222223`; any other text is the title of a new one. A single word that names no project is asked about before it becomes an issue. The worktree goes in `.claude/worktrees/<number>-<title>` of the main checkout, on a branch from the latest base branch on `origin` (`main`, unless the project's `suede.json` names another). Env files are the `.env`, `.env.*` and `.dev.vars` files at the top of the main checkout that git ignores; they are linked, so a secret you rotate is new everywhere. Dependencies are installed with the package manager whose lockfile is there. If the issue has a worktree already, `start` takes you there and adds what is missing, so it also finishes an install that was stopped. A task that Claude is working on is left alone.

**Delegating.** `suede delegate` asks which project the goal is for. "New project…" makes one first, just as `suede new` does, and "More than one, or not sure" leaves it to you and Claude. Then it asks four questions:

1. Describe the goal
2. Curveballs to consider
3. Starting shape to consider
4. Additional comments

Enter skips each of the last three. A paste of several lines stays in one answer, which shows its line breaks as `↵`; only an Enter that you press ends it. A project you name is not asked for, and a goal you type, as in `suede delegate pantry "Add recipe search"`, is filled in at the first question. Escape starts nothing.

`suede` itself files no issue for a new goal. It opens Claude in `@home` with your answers word for word. Claude first names faults in the goal that would be costly, three at most, or says that there are none. Then it shows you the issue, files it after your yes, and goes on from there. An issue that is there already, as in `suede delegate pantry 12`, is not asked about: Claude opens with it.

- **A file or a pipe in place of the questions:** `suede delegate pantry --from goal.md`, or `pbpaste | suede delegate pantry`. Claude still opens in your terminal and takes your keys. With both, `--from` counts. Nothing starts when the file cannot be read or there is no text.
- **Where there is no terminal**, only a file or a pipe works. The session then starts in the background and waits for you in `@home`. Without a project named, it counts as not sure.
- **To have issues filed without seeing them first**, set `"delegate": "auto"` in the project's `suede.json`. Claude still names costly faults before that, and gives you the link. An issue on a public project stays public. `"ask"` is the default, and any other value counts as `"ask"` and is named. For a goal in several projects, one that is `"ask"` makes all of them wait for your yes. `suede new` does not take the setting over from the template.

**Moving your terminal.** No program can change the folder of the shell it runs in. So the first `start` or `go` asks whether to add one line to your zsh or bash startup file, which loads a small function that does. Say no and `suede` prints the `cd` command and copies it. `suede config terminal on` or `off` changes your mind; `off` removes exactly that line.

**Removing.** `prune` and `close` name what would be lost before they ask, and Enter removes nothing: uncommitted files, commits that are nowhere on `origin`, and ignored files such as an env file that is not a link. A worktree that someone works in is never removed, nor is a branch on `origin`. For each branch that goes, `suede` prints the command that brings it back. `prune --yes` removes only merged worktrees that hold nothing else, and `prune --dry-run` only says what it would remove. A squash merge counts as merged when the pull request had your last commit.

**Merging.** `merge` holds a pull request to its checks, and one that Claude built to its review as well. For work you did yourself without a review, it says so and asks.

**Test results of a pull request.** `suede results` quotes the test summary of a green run from the workflow `suede-ci`. On GitHub it reads the step that runs `python3 .suede/checks.py ci` in the job `checks`, and, when there is a job named `javascript`, the step that runs `pnpm test` in that one. A job of that name without that step is named on the `Tests:` line as one that cannot be read.

**After a merge.** `suede merge` moves your main checkout on to the merged commit when it is on the base branch. Uncommitted files that are exactly what the merge brings do not stop it, and no other file of yours is touched. If the merge would overwrite one that differs, nothing in the checkout changes: `suede` names every file in the way and prints a command that brings the merge in and keeps each version of each file.

**Sessions that Claude works in.** Each task that Claude takes on has one session that builds it, and others that review and test it. Suede ends a builder's session when its pull request has merged, or when another round of the same task begins, and a reviewer's or tester's once it has recorded its verdict. `claude --resume` still opens the conversation. A session that you opened yourself is never ended.

**When the host or `origin` does not answer.** No command waits for a password or a silent server, and none takes a failed answer for "no pull request". A remote that has not answered in 12 seconds is given up, before anything is made. A download or upload may take as long as it needs; it stops after a minute in which nothing moves. The message names the remote, how it was reached and the likely cause, and then gives git's own words:

```
`git fetch` failed with origin (https://github.com/someone/pantry.git, over https): login refused
Git said:
fatal: could not read Username for 'https://github.com': terminal prompts disabled
```

### Projects

| Command                          | What it does                                                                                        |
| -------------------------------- | --------------------------------------------------------------------------------------------------- |
| `suede list [--json]`            | Each project's version, open issues and work in progress                                            |
| `suede new [name] [--host …]`    | Creates a project from the template, on `tangled` or `github`. `--owner` picks the Tangled account  |
| `suede clone [url]`              | Downloads a project to `~/Developer/<name>`, from Tangled or GitHub                                 |
| `suede add [folder]`             | Puts a project you already have on your list                                                        |
| `suede move [project] [target]`  | Moves a project from GitHub to Tangled. `--back` returns it                                         |
| `suede login <handle>`           | Signs you in to Tangled, in your browser                                                            |
| `suede config [setting] [value]` | Changes the terminal, the backup, signed commits, session reviews, or how a project's versions work |
| `suede remove [project]`         | Takes a project off your list. Its files stay                                                       |

`suede new` asks for the name, a one-line purpose, how versions work and where its repository goes: Tangled first, then GitHub, private or public, or nowhere yet. Each choice on Tangled names the account that will own the repository, such as `Tangled, private, as ada.example`, and every account you are signed in to has its own. `--host tangled` or `--host github` leaves only that host's choices, and `--owner ada.example` only that account's on Tangled. Where nobody can answer, `--host tangled` with several accounts stops and asks for `--owner`. Then it copies the template's latest tag to `~/Developer/<name>`, installs, commits, adds the git hooks, and puts the project on your list. `pnpm create suede` does the same; without Suede set up on the Mac it leaves out the last two.

A private project is never made public: when Tangled cannot keep a repository private, `new` stops before it makes one. When a private repository is made and its CI does not start to run for it, the project is kept, and `new` says how to finish. Tangled is on offer once you are signed in to it, with `suede login <handle>`.

Git pushes to Tangled with your ssh key, so before `new` makes a repository there it asks Tangled which of the accounts you are signed in to has that key. When it is the owner, nothing is asked. When it is another account of yours, as with an organisation's repository, `new` names that account and the repository and asks whether it may read and push. Enter alone means no. After a no nothing is made, and `new` says where to add the key to the owner's account instead. After a yes only that account becomes a collaborator, and it is removed again if git still may not push. If Tangled takes the key for none of your accounts, `new` stops before it makes anything and says what to do. If Tangled gives no clear answer, nobody is added and `new` goes on. When the key is on the owner and on another account too, Tangled may count it as the other's; `new` then asks the same question once the repository is there.

`suede clone` takes any address, `<owner>/<name>` on GitHub, or `<handle>/<name>` on Tangled, such as `ada.example/pantry`. Without one it lists your repositories on GitHub. Take `<handle>/<name>` for a project on Tangled that is private or that you push to: it goes over ssh with your key. The address of its page goes over https, which can only read what is public. Where Suede may not work on the project yet, `clone` says why and what to do.

`suede add` offers Suede's own files (`suede.json`, the CI workflows, the git hooks and the pull request template) for a project you can push to, on a new branch. Hooks, workflows and templates you have already are kept and named. You set a project up, with `new`, `add` or `move`: a Claude session cannot write to a project's folder before that.

### Moving a project to Tangled

```bash
suede move pantry                         # asks where, and offers <your handle>/pantry
suede move pantry studio.example/larder   # an organisation's repository, under another name
suede move pantry --back                  # GitHub again
```

The target is an empty repository, one that has an earlier state of your `main`, or a new one. A new one goes under any account you are signed in to with `suede login`; an organisation is an account there like yours. A project that is private on GitHub, or of which that is not known, goes to a private repository only: a new one is made private, and a public one is refused. A target that exists already has to let in the account that your ssh key is on, because git goes there with that key; otherwise `move` stops before it changes anything and says where to let it in.

1. `move` shows the target and who can see it, what it pushes, and the pull requests and issues that stay on GitHub, and asks once. `--yes` answers that. For a new repository it first asks Tangled which of your accounts has your ssh key. If that is not the owner, the plan names the account, and a second question asks whether it may read and push; `--yes` does not answer that one. Where nobody can answer, or when Tangled takes your key for none of your accounts, nothing is made. Your `main` must be checked out and up to date with GitHub, with no Claude at work in the project.
2. It pushes `main`, with Suede's setup files as one commit on top, and every tag. That is your own push, with your key. It never forces one, and pushes nothing to GitHub.
3. It checks that Suede's account can read and push there. In your own repository it has made Suede a collaborator; for an organisation's it names the page where you do that. In a new repository it has let in the one account of yours that you said yes to, and removed it again if git still may not push; if it cannot be removed, `move` says so and names the Access page. [`new`](#projects) does the same.
4. Only then does `origin` become Tangled. GitHub stays as the remote `github`. Uncommitted files of yours are as they were.
5. It waits up to 5 minutes for CI on `main`. When that fails, it names the step.

If it stops anywhere, the project is still on GitHub and works as before. Run the same command again: it goes on from there. If you edited one of Suede's files in between, such as `suede.json`, it names the file and stops, so that your edit is not overwritten. The project keeps its name on your list, also when the repository is called something else.

`--back` makes GitHub `origin` again, keeps Tangled as the remote `tangled`, and deletes nothing. It names the commits that GitHub does not have, and the command that pushes them.

### Tangled and GitHub

A project is on [Tangled](https://tangled.org) or on GitHub, and every command works on both. Its `origin` says which. `"host": "tangled"` or `"host": "github"` in its `suede.json` goes before that: set it for a knot of your own. `suede init` writes `"tangled"` for a project that has no `origin` yet. An address that is neither, with no `host`, counts as GitHub.

You act as yourself on both, with your own login: `gh auth login`, and `suede login <handle>` for Tangled. Suede changes neither your git settings nor your ssh keys. In a project's `.git/config`, only `suede move` changes anything: the remotes, and what the base branch tracks.

**Signing in to Tangled.** `suede login ada.example` opens your browser, where you approve the sign-in on your account's own server. The page calls Suede "Tangled CLI", which is the name that Tangled gives every program of this kind. Suede never sees a password. Deny it, close the page for 5 minutes, press Ctrl-C or approve it as another account, and the login you had stays as it was.

- **You may sign in to several accounts**, such as an organisation's. In a repository that one of them owns, that one acts; everywhere else, the one you signed in to last. `suede new` never picks one for you: it asks which account owns the new repository, or takes `--owner <handle>`.
- **A login ends 14 days after you signed in**, however much you use it. `suede doctor` says when. No command opens a browser by itself: without a login it stops, and names the command to run.
- **The logins are in `~/.suede/tangled-logins`**, for this Mac's user alone. Claude cannot read them, and cannot run `suede login`.

**Private repositories** on Tangled work as public ones do, for whoever the owner let in. For anyone else Tangled does not say whether there is one, so `suede` says that it is private or does not exist, and on which page its owner lets you or Suede in.

What differs on Tangled:

- **Claude has an account of its own there**, so you can always tell who wrote a commit, a pull request or a comment. See "Suede's account on Tangled" below. On GitHub Claude still works under your account.
- **A merge is a merge commit** of the exact commit that was reviewed and checked, where GitHub gets a squash. If the network drops half-way, the same command finishes it.
- **A question from Claude is a label**, `suede: stopped`, where GitHub has a draft. It holds the merge until Claude goes on.
- **CI is `.tangled/workflows/suede-ci.yml`.** All of a run has 5 minutes unless its spindle allows more. Your `.suede/setup.sh` runs there as it does on GitHub, with a Node there already when the project has a `package.json`; let it install what else your commands need. CI has no secret and no login, so it does not read the pull request's description. `suede merge` and `suede automerge` do, and refuse one out of its format, or a raised limit that `## Ask` does not state. In a private repository CI cannot fetch the base branch either: there the secret scan reads the whole history, and the merge looks for added stub and hack markers.
- **Suede looks for commits that went around it.** On GitHub the workflow `suede-gate.yml` does that. On Tangled, `merge`, `automerge`, `dispatch` and `night` name each commit that landed on the base branch without a merge by Suede on this Mac, and file one issue for it.
- **Cloud sessions do not work**, because they get their repository from GitHub.

### Session reviews

`suede config session-review on` has Claude look at how each finished task went that it did for you: what went well, what went wrong, and what change to Suede would prevent it. It is off by default, and `off` turns it off again. For each problem worth fixing you get a short card, and only your yes files an issue, always on create-suede. So it needs a project called `create-suede` on your list. Those issues are public: one about a task in any other project does not name the project. Tasks that started before you turned it on are not reviewed. Setup and update keep your choice, and `suede doctor` shows a note while it is on.

### Releases

| Command                                                             | What it does                                                                    |
| ------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `suede notes [project]`                                             | One line for each change merged since the last release                          |
| `suede release [project] [patch\|minor\|major] [--dry-run] [--yes]` | Tags what has merged and pushes the tag. `--dry-run` only says what it would do |
| `suede publish [project] [patch\|minor\|major]`                     | The same, and then runs the project's own publish command                       |

Both work from any folder and any branch, and leave your checkout as it is. They show what has merged since the last release and ask one yes or no before anything is tagged. `--yes` answers it for `release`; `publish` always asks, in a terminal.

**The version** follows the date (chronver: `2026.12.21`, then `2026.12.21.1`) or the size of the change (semver), which it asks for unless you pass `patch`, `minor` or `major`. When `package.json` on the base branch is already ahead of the newest tag, that version is used.

**The tag** goes on origin's base branch, once CI has passed there. When `package.json` or `package-lock.json` there says another version, the tag is on one commit on top that only changes the version. That commit is not pushed to the branch, so `package.json` there stays behind and the newest tag says what the version is.

**To publish**, say how in `suede.json` on the base branch:

```json
{ "commands": { "publish": "pnpm --silent put-out" } }
```

It is one command, for whatever your project needs: a package, an app, a site. It runs on your terminal, so it can ask you things, in a temporary clone of the tag. `SUEDE_RELEASE` is the version, without a `v`. Nothing is installed in that clone. The release is out when the command exits 0.

If it fails, run `suede publish` again: it goes on with the same version and runs the same command again. So write the command to look first at what is done already. Until a release is out, plain `suede` offers it, and so it does with merged changes that no release has.

The command is the one in the tag. If that one is broken, merge the fix, run `suede release` for the next version, and then `suede publish`.

Nothing is tagged when nothing has merged since the last release, when CI on the base branch is red, or when something else merged while you were answering. In a project with CI, the last commit on the base branch needs a run of its own. When a merge starts none, as with `[skip ci]`, Suede stops after five minutes, and you can release with the next merge that does. A tag on a commit that never merged is neither pushed nor run.

### What Claude may not do

A Claude session has its own commands. `start`, `go`, `delegate` as you run it, `clone`, `add`, `move`, `remove`, `config`, `close`, `release` and `publish` are refused there, and so is a merge without a review. It may use `list`, `issue`, `notes`, `prune --dry-run` and `prune --yes`. It may also hand over a goal, with `/usr/local/suede/bin/suede delegate [project] --from <file>`: that starts a session in the background, which waits in `@home` for you and follows the project's `delegate` setting. A session that works on a task, and the one that runs a night, may not. `close <task-id>` marks a worker's task closed, and with `--json` only says that it would. A command that would have to ask where nobody can answer exits 1 and names what is missing.

Who acts is settled by one environment variable, `SUEDE_ACTS_AS=suede`. Suede's settings for Claude Code set it for every session, and the guard refuses a `suede` command that lacks it or tries to change it. You never set it: without it, you act. It works under `--root` too, which is how to try out both.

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

`suede setup` puts the rest of Suede in place: the guard that every Claude Code session runs behind, the plugin with its agents and skills, the settings for both, and the instructions for the session you run them all from. Everything but `new` needs it. `suede doctor` checks that it is in place, and says for each failure what clears it. A default mode that you changed yourself is a note, not a failure.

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

### Suede's account on Tangled

Claude can work on a Tangled project once Suede has an account there. Make one, add an ssh key without a passphrase to it, and keep that key in your ssh folder, which Claude cannot read. Then run:

```bash
suede setup --tangled <handle> --key <path of its private key>
```

It checks the key with Tangled and opens your browser, where you approve the sign-in as that account. The login is apart from yours. Like yours it ends 14 days after the sign-in: run `suede setup --tangled <handle>` again then. `suede doctor` says when that will be, and `suede night start` refuses when it is before the night ends and a project that wants nights is on Tangled. A sign-in that does not come about leaves the login that was there.

If you signed Suede in with an earlier version, which used the `tangled` program and an app password, run `suede setup --tangled <handle>` once. Nothing uses the old login or the program any more.

Suede's account owns nothing. It is a collaborator on your repositories: `suede new` and `suede move` add it. For a repository you have already, add it on the repository's page under Settings → Access. Suede asks the repository's git server whether it may push, which changes nothing there. Where it may not, no task starts, and `suede` prints the address of that page. Claude's workers there reach tangled.org, the project's git server and its CI without `allowed_hosts`. `suede init` and `suede add` check that Suede can push there and read `origin`; if it cannot, they say why and what to do, and finish all the same.

Suede signs in to Tangled's git as `git` with its own key, whatever user your `origin` names, so an address copied from the repository's page works. Your own commands use `origin` as you wrote it. With someone else's handle in front, Tangled refuses your key, and `suede` prints the `git remote set-url` command that puts `git` there.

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

`suede update` prints the installed and the new version and everything that will change, and asks for your password only when the guard or its settings change. It also backs up what changed in `@home`, so run it when you want a backup now. When npm has a newer version, it says so first, with the line that gets it. mise waits a day before it installs a new version; until then `suede update` says from when on it will.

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

The locked copy then goes to `/tmp/try-suede/usr/local/suede`, the managed settings to `/tmp/try-suede/Library`, and `/tmp/try-suede/home` is the home folder. It needs no password. The folder must be new, empty, or one that `--root` made before. It has no sign-in to GitHub or Tangled, not even one from `GH_TOKEN`.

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
