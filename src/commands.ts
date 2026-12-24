import { runAdd } from './add.ts';
import type { FlagKind, Flags } from './args.ts';
import { runClone } from './clone.ts';
import { runConfig } from './config.ts';
import { Exit, type Context } from './context.ts';
import { runDelegate } from './delegate.ts';
import { runMerge, runPr, runTest } from './finish.ts';
import { runGo } from './go.ts';
import { runIssue } from './issue.ts';
import { runLocked, waitingOutCtrlC } from './locked-copy.ts';
import { runMove } from './move-project.ts';
import { runNew } from './new.ts';
import { runNotes } from './notes.ts';
import { runPublish } from './publish.ts';
import { runRelease } from './release.ts';
import { runRemove } from './remove-project.ts';
import { runClose, runPrune } from './remove-work.ts';
import { runStart } from './start.ts';

export interface Command {
	summary: string;
	/** Its arguments, as its help shows them. */
	usage?: string;
	flags?: Record<string, { kind: FlagKind; help: string }>;
	/** How many words it takes at most. */
	words: number;
	/** Whether everything after its name is passed on as it is, flags too. */
	passesOn?: boolean;
	/** Why Claude may not run it, for one that is the person's. */
	personOnly?: string;
	run: (context: Context, words: string[], flags: Flags) => Promise<void>;
}

const DISPATCH = 'Claude starts work with `/usr/local/suede/bin/suede dispatch`.';
const HAND_OVER =
	'Claude hands a goal over with `/usr/local/suede/bin/suede delegate [project] --from <file>`.';
const INIT = 'Claude sets a project up with `/usr/local/suede/bin/suede init`.';
const ASK_THEM = 'Ask the person to run it in their own terminal.';

const YES = { kind: 'boolean', help: 'Answer yes, and ask nothing' } as const;

/** What a person types day to day, in the order that `suede help` shows it. */
export const COMMANDS: Record<string, Command> = {
	start: {
		summary: 'Do a task yourself',
		usage: '[project] [issue or title]',
		words: 2,
		personOnly: DISPATCH,
		run: runStart
	},
	delegate: {
		summary: 'Hand Claude a goal, or an issue to do',
		usage: '[project] [goal or issue]',
		flags: {
			from: {
				kind: 'string',
				help: 'A file with the goal and its context, in place of the questions; piped text does the same'
			}
		},
		words: 2,
		personOnly: HAND_OVER,
		run: runDelegate
	},
	issue: {
		summary: 'Note an issue without leaving your task',
		usage: '[project] [title]',
		words: 2,
		run: runIssue
	},
	go: {
		summary: 'Move to a project, a task or home',
		usage: '[project or home] [task]',
		words: 2,
		personOnly: DISPATCH,
		run: runGo
	},
	test: {
		summary: 'Run the quick tests',
		flags: { all: { kind: 'boolean', help: 'Run the slow ones too' } },
		words: 0,
		run: runTest
	},
	pr: {
		summary: 'Open a pull request',
		flags: {
			title: { kind: 'string', help: 'Its title; without it, that of the issue' },
			'body-file': { kind: 'string', help: 'Its description; without it, one from the commits' },
			tier: { kind: 'string', help: 'R0, R1 or R2' },
			draft: { kind: 'boolean', help: 'Open it as a draft, without running the tests' }
		},
		words: 0,
		run: runPr
	},
	merge: {
		summary: 'Merge and tidy up',
		usage: '[project] [task]',
		flags: {
			pr: { kind: 'string', help: 'The pull request, by its number or key, in place of the task' },
			project: { kind: 'string', help: 'The project that --pr is in' },
			repo: { kind: 'string', help: 'The folder of the project that --pr is in' },
			'without-test': {
				kind: 'boolean',
				help: 'Merge an R0 pull request whose hands-on test was blocked'
			}
		},
		words: 2,
		run: runMerge
	},
	close: {
		summary: 'Close an issue and remove its worktree',
		usage: '[project] [issue]',
		flags: {
			reason: { kind: 'string', help: 'completed or "not planned"' },
			yes: YES
		},
		words: 2,
		run: runClose
	},
	prune: {
		summary: 'Remove worktrees whose work has merged',
		usage: '[project]',
		flags: {
			'dry-run': { kind: 'boolean', help: 'Show what would go, and change nothing' },
			yes: { kind: 'boolean', help: 'Remove merged ones that hold nothing else, and ask nothing' }
		},
		words: 1,
		run: runPrune
	},
	notes: { summary: 'See the release notes', usage: '[project]', words: 1, run: runNotes },
	release: {
		summary: 'Give what has merged a version and a tag',
		usage: '[project] [patch|minor|major]',
		flags: {
			'dry-run': { kind: 'boolean', help: 'Show the version and the notes, and change nothing' },
			yes: YES
		},
		words: 2,
		personOnly: ASK_THEM,
		run: runRelease
	},
	publish: {
		summary: "Release what has merged, and put it out with the project's own command",
		usage: '[project] [patch|minor|major]',
		words: 2,
		personOnly: ASK_THEM,
		run: runPublish
	},
	list: {
		summary: 'List your projects',
		flags: { json: { kind: 'boolean', help: 'Print everything about them as JSON' } },
		words: 0,
		run: async (context, _words, flags) => {
			const code = runLocked(context, ['list', ...(flags.json ? ['--json'] : [])]);
			if (code !== 0) throw new Exit(code);
		}
	},
	new: {
		summary: 'Create a project',
		usage: '[name]',
		flags: {
			host: { kind: 'string', help: 'Where its repository goes: tangled or github' },
			owner: {
				kind: 'string',
				help: 'The account on Tangled that owns its repository, such as ada.example'
			}
		},
		words: 1,
		run: async (context, words, flags) => {
			await runNew(context, words, flags);
		}
	},
	clone: {
		summary: 'Download a project from a URL or your GitHub',
		usage: '[url]',
		words: 1,
		personOnly: INIT,
		run: runClone
	},
	add: {
		summary: 'Set up a project you already have',
		usage: '[folder]',
		words: 1,
		personOnly: INIT,
		run: runAdd
	},
	move: {
		summary: 'Move a project from GitHub to Tangled',
		usage: '[project] [<owner>/<name>]',
		flags: {
			back: { kind: 'boolean', help: 'Go back to GitHub, and delete nothing' },
			yes: YES
		},
		words: 2,
		personOnly: ASK_THEM,
		run: runMove
	},
	login: {
		summary: 'Sign in to Tangled in your browser',
		usage: '<handle>',
		words: 1,
		personOnly: ASK_THEM,
		run: async (context, words) => {
			if (words.length === 0) {
				throw new Error('suede login needs the account: suede login ada.example');
			}
			const code = waitingOutCtrlC(() => runLocked(context, ['login', ...words]));
			if (code !== 0) throw new Exit(code);
		}
	},
	config: {
		summary: "Change a project's settings",
		usage: '[setting] [on, off or a project]',
		words: 2,
		personOnly: ASK_THEM,
		run: runConfig
	},
	remove: {
		summary: 'Remove a project from your list',
		usage: '[project]',
		words: 1,
		personOnly: ASK_THEM,
		run: runRemove
	},
	'rogue-mode': {
		summary: "Start one Claude session without Suede's rules",
		usage: '[claude arguments]',
		words: 0,
		passesOn: true,
		personOnly: ASK_THEM,
		run: async (context, words) => {
			// Ctrl-C belongs to Claude; the locked copy waits for the session's real end and records it.
			process.on('SIGINT', () => {});
			const code = runLocked(context, ['rogue-mode', ...words]);
			if (code !== 0) throw new Exit(code);
		}
	}
};

/** Commands that were renamed, by what does their work now. */
export const GONE: Record<string, string> = { task: 'start', done: 'prune' };

/** Flags that went away, by what to do in their place. */
export const GONE_FLAGS: Record<string, Record<string, string>> = {
	release: {
		tag: 'suede release --tag is gone. suede release now tags what is on origin by itself, without a commit on a branch before it.'
	}
};

/** What the locked copy and the package's `bin/suede` do themselves. */
export const FROM_THE_PACKAGE: Record<string, string> = {
	setup: 'Install everything',
	update: 'Bring Suede up to date'
};
export const DOCTOR = 'Find problems and how to fix them';

/** Commands of the locked copy that Claude runs, or that are seldom needed by hand. */
export const FOR_CLAUDE: Record<string, string> = {
	delegate: 'Hand a goal to a new session in @home, which waits there for the person',
	dispatch: 'Start a worker session in its own worktree',
	status: 'List the open tasks of workers',
	wait: "Wait until CI has answered on a worker's pull request, or another goal's pull request has merged",
	estimate: 'Estimate a task from earlier ones',
	show: "Print a pull request's description and diff",
	results: "Print a pull request's review, hands-on test and CI",
	automerge: 'Merge a pull request that needs no yes from you',
	'update-branch': "Merge the base branch into a task's branch",
	issues: "Print a project's issues",
	'issue-create': 'File an issue with a description',
	'issue-close': 'Close an issue that a pull request fixed, or a duplicate',
	check: 'Run the quick tests and look for unfinished work',
	'check-body': 'Check the format of a description or comment',
	verdict: 'Record a review or a hands-on test',
	tier: 'Print the lowest tier that the changed files allow',
	drift: 'Print what merged by itself since the last check',
	fetch: 'Fetch origin for the current repository',
	init: "Add Suede's files to a project",
	work: 'Open a Claude session for a task in its own worktree',
	'rex-label': 'Name this Rex tab after the task',
	ledger: 'Summarize prompts, denials and estimates',
	'session-review': 'Print how a finished task went, once the person turned that on',
	night: 'Start, stop or report an unattended night',
	sim: 'Drive a throwaway iOS Simulator'
};

/** Steps that other commands run, which no help page names. */
export const STEPS = [
	'install',
	'terminal',
	'versioning',
	'session-review-setting',
	'reach',
	'move-files',
	'moved',
	'on-tangled'
];
