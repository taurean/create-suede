#!/usr/bin/env node
import { parse } from '@bomb.sh/args';
import * as prompts from '@clack/prompts';
import { DONE_USAGE, runDone } from '../done.ts';
import { NEW_USAGE, runNew } from '../new.ts';
import { RELEASE_USAGE, runRelease, runReleaseTag } from '../release.ts';
import { runSuede, takeRoot, type CommandLine } from '../routing.ts';
import { runTask, TASK_USAGE } from '../task.ts';
import { newerVersionNotice, runVersion } from '../version.ts';

const USAGE = `Usage: suede <command>

Commands:
  new [name]              ${NEW_USAGE}
  task <type>/<slug>      ${TASK_USAGE}
  done                    ${DONE_USAGE}
  release [level] [--tag] ${RELEASE_USAGE}
  setup                   Sets Suede up on this Mac, with ~/Developer/@home and, if you like, a private backup of it.
  update                  Brings that to this package's version, and backs up what changed in @home.
  <anything else>         Runs Suede's own command of that name, such as status or doctor.

Options:
  --root <dir>    Goes first: act as if <dir> were the disk, to try Suede without touching this machine
  -h, --help      Show this message
  -v, --version   Show this CLI's version, the latest create-suede and suede, and drift`;

type Handler = (rest: string[], tag: boolean) => Promise<void>;

const COMMANDS: Record<string, Handler> = {
	new: (rest) => runNew(rest[0]),
	task: (rest) => runTask(rest[0]),
	done: () => runDone(),
	release: (rest, tag) => (tag ? runReleaseTag() : runRelease(rest[0]))
};

function fail(error: unknown): never {
	prompts.log.error(error instanceof Error ? error.message : String(error));
	process.exit(1);
}

function runOwn({ root, args: argv }: CommandLine): void {
	const args = parse(argv, {
		boolean: ['help', 'tag', 'version'],
		alias: { h: 'help', v: 'version' }
	});
	const [command, ...rest] = args._.map(String);
	const handler = command === undefined ? undefined : COMMANDS[command];
	if (args.help) {
		console.log(USAGE);
	} else if (args.version) {
		runVersion().catch(fail);
	} else if (command === undefined) {
		console.log(USAGE);
	} else if (!handler) {
		console.error(`Unknown command: ${command}\n\n${USAGE}`);
		process.exit(1);
	} else if (root !== undefined) {
		throw new Error(`--root does not apply to \`suede ${command}\`, which works on a project.`);
	} else {
		handler(rest, Boolean(args.tag)).catch(fail);
	}
}

function main(argv: string[]): void {
	const line = takeRoot(argv);
	const [first] = line.args;
	if (first === undefined || first.startsWith('-') || Object.hasOwn(COMMANDS, first)) {
		runOwn(line);
	} else {
		process.exitCode = runSuede(line);
		if (first === 'update' && process.exitCode === 0) {
			newerVersionNotice().then((notice) => {
				if (notice !== undefined) console.log(notice);
			}, fail);
		}
	}
}

try {
	main(process.argv.slice(2));
} catch (error) {
	console.error(`suede: ${(error as Error).message}`);
	process.exitCode = 1;
}
