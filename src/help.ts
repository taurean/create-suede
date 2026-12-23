import {
	COMMANDS,
	DOCTOR,
	FOR_CLAUDE,
	FROM_THE_PACKAGE,
	GONE,
	STEPS,
	type Command
} from './commands.ts';
import { paint } from './style.ts';

const HELP = 'List every command, or explain one';
const GROUPS: Record<string, string[]> = {
	Tasks: ['start', 'delegate', 'issue', 'go', 'test', 'pr', 'merge', 'close', 'prune'],
	Releases: ['notes', 'release', 'publish'],
	Projects: ['list', 'new', 'clone', 'add', 'config', 'remove']
};
const COLUMN = 16;

function row(name: string, summary: string): string {
	return `  ${paint('cyan', name.padEnd(COLUMN))}${summary}`;
}

export function everydayHelp(): string {
	const sections = Object.entries(GROUPS).map(([title, names]) => [
		paint('bold', title),
		...(title === 'Tasks' ? [row('(just suede)', 'Show what needs you')] : []),
		...names.map((name) => row(name, COMMANDS[name]?.summary ?? ''))
	]);
	const login = COMMANDS.login?.summary ?? '';
	const suede = { help: HELP, ...FROM_THE_PACKAGE, login, doctor: DOCTOR };
	sections.push([
		paint('bold', 'Suede'),
		...Object.entries(suede).map(([name, summary]) => row(name, summary))
	]);
	return [
		...sections.map((lines) => lines.join('\n')),
		"suede help <command> explains one. suede help claude lists Claude's commands."
	].join('\n\n');
}

function claudesHelp(): string {
	const rows = Object.entries(FOR_CLAUDE).map(([name, summary]) => row(name, summary));
	return [
		paint('bold', "Claude's commands"),
		...rows,
		'',
		'suede <command> --help explains one.'
	].join('\n');
}

export function commandHelp(name: string, { summary, usage, flags = {} }: Command): string {
	const lines = [`${paint('bold', `suede ${name}`)}${usage ? ` ${usage}` : ''}`, summary];
	const options = Object.entries(flags).map(([flag, { help }]) => row(`--${flag}`, help));
	if (options.length > 0) lines.push('', ...options);
	if (usage?.includes('[')) {
		lines.push('', 'Everything in brackets is optional. Suede uses where you are, or asks.');
	}
	return lines.join('\n');
}

/** How many letters have to change to make `a` into `b`; two that changed places count as one. */
function distance(a: string, b: string): number {
	const rows = Array.from({ length: a.length + 1 }, (_, i) =>
		Array.from({ length: b.length + 1 }, (_unused, j) => (i === 0 ? j : j === 0 ? i : 0))
	);
	const at = (i: number, j: number) => rows[i]?.[j] ?? 0;
	for (let i = 1; i <= a.length; i++) {
		for (let j = 1; j <= b.length; j++) {
			const change = a[i - 1] === b[j - 1] ? 0 : 1;
			let least = Math.min(at(i - 1, j) + 1, at(i, j - 1) + 1, at(i - 1, j - 1) + change);
			if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) {
				least = Math.min(least, at(i - 2, j - 2) + 1);
			}
			(rows[i] as number[])[j] = least;
		}
	}
	return at(a.length, b.length);
}

function closestCommand(typed: string): string | undefined {
	const names = [
		...Object.keys({ ...COMMANDS, ...FROM_THE_PACKAGE, ...FOR_CLAUDE }),
		'help',
		'doctor'
	];
	const [best] = names
		.map((name) => ({ name, changes: distance(typed, name) }))
		.sort((a, b) => a.changes - b.changes);
	return best && best.changes <= Math.min(2, typed.length - 1) ? best.name : undefined;
}

/** Whether the locked copy has the command and it is no everyday one. */
export function isPassedOn(name: string): boolean {
	return name === 'doctor' || STEPS.includes(name) || Object.hasOwn(FOR_CLAUDE, name);
}

export function unknownCommand(name: string): string {
	const successor = Object.hasOwn(GONE, name) ? GONE[name] : undefined;
	if (successor) return `suede ${name} is gone. Its work is done by suede ${successor}.`;
	const closest = closestCommand(name);
	return `unknown command "${name}" for suede\n\n${
		closest ? `Did you mean this?\n  suede ${closest}` : 'Run suede help to list the commands.'
	}`;
}

/** `suede help [command]`. */
export function helpFor(name: string | undefined): string {
	if (name === undefined) return everydayHelp();
	if (name === 'claude') return claudesHelp();
	const command = Object.hasOwn(COMMANDS, name) ? COMMANDS[name] : undefined;
	if (command) return commandHelp(name, command);
	const summary = { help: HELP, doctor: DOCTOR, ...FROM_THE_PACKAGE, ...FOR_CLAUDE }[name];
	if (summary) return `${paint('bold', `suede ${name}`)}\n${summary}`;
	throw new Error(unknownCommand(name));
}
