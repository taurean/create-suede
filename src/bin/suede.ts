#!/usr/bin/env node
import { readArguments } from '../args.ts';
import { Cancelled } from '../ask.ts';
import { COMMANDS, FROM_THE_PACKAGE, GONE_FLAGS, type Command } from '../commands.ts';
import { Exit, type Context } from '../context.ts';
import { commandHelp, everydayHelp, helpFor, isPassedOn, unknownCommand } from '../help.ts';
import { isSetUp, requireCurrent, runLocked, waitingOutCtrlC } from '../locked-copy.ts';
import { runFromPackage, takeRoot } from '../routing.ts';
import { enterRoot } from '../scratch-root.ts';
import { runToday } from '../today.ts';
import { newerVersionNotice, runVersion } from '../version.ts';
import { readContext } from './read-context.ts';

const EVERY_FLAG = new Set(Object.values(COMMANDS).flatMap(({ flags = {} }) => Object.keys(flags)));

async function runOwn(context: Context, name: string, command: Command, argv: string[]) {
	const gone = Object.entries(GONE_FLAGS[name] ?? {}).find(([flag]) => argv.includes(`--${flag}`));
	if (gone) throw new Error(gone[1]);
	const passedOn = command.passesOn && !['--help', '-h'].includes(argv[0] ?? '');
	const { words, flags } = readArguments(
		name,
		passedOn ? [] : argv,
		Object.fromEntries(Object.entries(command.flags ?? {}).map(([flag, { kind }]) => [flag, kind])),
		EVERY_FLAG,
		command.words
	);
	if (flags.help) {
		console.log(commandHelp(name, command));
		return;
	}
	if (command.personOnly && context.inClaudeSession) {
		throw new Error(`suede ${name} is for the person only. ${command.personOnly}`);
	}
	// `new` also works for someone who has not set Suede up, and `publish` finishes an update itself.
	if (name !== 'publish' && (name !== 'new' || isSetUp(context))) requireCurrent(context);
	await command.run(context, passedOn ? argv : words, flags);
}

async function main(argv: string[]): Promise<void> {
	const line = takeRoot(argv);
	const [first, ...rest] = line.args;
	if (first !== undefined && (Object.hasOwn(FROM_THE_PACKAGE, first) || first === 'lock')) {
		if (first === 'update' && !rest.some((word) => word === '--help' || word === '-h')) {
			const notice = await newerVersionNotice();
			if (notice !== undefined) console.log(notice);
		}
		// It enters the root itself, once it has seen that the folder may be used as one.
		process.exitCode = waitingOutCtrlC(() => runFromPackage(line));
		return;
	}
	if (line.root !== undefined) enterRoot(line.root, process.env);
	const context = readContext(line.root);
	if (first === undefined) {
		requireCurrent(context);
		await runToday(context);
	} else if (first === '--version' || first === '-v') {
		await runVersion();
	} else if (first === '--help' || first === '-h') {
		console.log(everydayHelp());
	} else if (first.startsWith('-')) {
		throw new Error(`unknown flag: ${first}`);
	} else if (first === 'help') {
		console.log(helpFor(readArguments('help', rest, {}, EVERY_FLAG, 1).words[0]));
	} else {
		const name = first === 'ls' ? 'list' : first;
		const command = Object.hasOwn(COMMANDS, name) ? COMMANDS[name] : undefined;
		if (command) await runOwn(context, name, command, rest);
		else if (isPassedOn(name)) process.exitCode = runLocked(context, line.args);
		else throw new Error(unknownCommand(name));
	}
}

try {
	await main(process.argv.slice(2));
} catch (error) {
	if (error instanceof Exit) {
		process.exitCode = error.code;
	} else {
		const { message } = error as Error;
		if (error instanceof Cancelled) console.log(message);
		else console.error(message);
		process.exitCode = 1;
	}
}
