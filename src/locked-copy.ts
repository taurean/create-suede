import { spawn, spawnSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { constants } from 'node:os';
import { join } from 'node:path';
import type { Context } from './context.ts';
import { installedVersion } from './version.ts';

const FOLDER = '/usr/local/suede';
/** `bin/suede` writes this file into a folder it makes for `--root`. */
const ROOT_MARKER = '.suede-root';
/** `needs_a_yes` in `plugin/scripts/suede/cli.py` exits with this. */
const NEEDS_A_YES = 3;

/** The locked copy will do it only once a person says yes; the message says to what. */
export class NeedsYes extends Error {}

type Place = Pick<Context, 'root'>;

function folderIn({ root }: Place): string | undefined {
	const folder = join(root ?? '/', FOLDER);
	const isOurs = root === undefined || existsSync(join(root, ROOT_MARKER));
	return isOurs && existsSync(join(folder, 'bin', 'suede')) ? folder : undefined;
}

export function isSetUp(place: Place): boolean {
	return folderIn(place) !== undefined;
}

/** The program of the root-owned copy, which alone may read Suede's records, delete, close and merge. */
export function lockedCopy(place: Place): string {
	const folder = folderIn(place);
	if (folder) return join(folder, 'bin', 'suede');
	const { root } = place;
	const where = root === undefined ? 'on this machine' : `in ${root}`;
	const setup = root === undefined ? 'suede setup' : `suede --root ${root} setup`;
	throw new Error(`Suede is not set up ${where}. Run \`${setup}\` to set it up.`);
}

/** Whether the locked copy came from this version of the package, whose commands count on it. */
export function isCurrent(place: Place): boolean {
	const source = join(lockedCopy(place), '..', '..', 'SOURCE');
	return (
		existsSync(source) &&
		readFileSync(source, 'utf8').trim() === `create-suede ${installedVersion()}`
	);
}

/** Whether the locked copy is there and knows what this version asks of it. */
export function isUsable(place: Place): boolean {
	return isSetUp(place) && isCurrent(place);
}

export function requireCurrent(place: Place): void {
	if (isCurrent(place)) return;
	const update = place.root === undefined ? 'suede update' : `suede --root ${place.root} update`;
	throw new Error(
		`The installed Suede is not from this version of the package, ${installedVersion()}. Run \`${update}\` first.`
	);
}

/** The shell function's file, for the locked copy to know that the terminal can leave a folder it removes. */
function environment({ moveFile }: Context): NodeJS.ProcessEnv {
	return moveFile === undefined ? process.env : { ...process.env, SUEDE_MOVE_TO: moveFile };
}

/**
 * Runs what starts a program that signs someone in. Ctrl-C reaches both programs, and this one has
 * to wait for the other to say what became of the login.
 */
export function waitingOutCtrlC<T>(run: () => T): T {
	const wait = () => {};
	process.on('SIGINT', wait);
	try {
		return run();
	} finally {
		process.off('SIGINT', wait);
	}
}

/** Runs a command of the locked copy on this terminal, and returns its exit code. */
export function runLocked(context: Context, args: string[]): number {
	const program = lockedCopy(context);
	const { status, signal, error } = spawnSync(program, args, {
		stdio: 'inherit',
		cwd: context.cwd,
		env: environment(context)
	});
	if (error) throw new Error(`Cannot run ${program}: ${error.message}`, { cause: error });
	return status ?? 128 + constants.signals[signal ?? 'SIGKILL'];
}

/**
 * What a command of the locked copy prints. Its complaint is the error's message. `onFirstLine` gets
 * the first line as soon as it is there.
 */
export async function askLocked(
	context: Context,
	args: string[],
	onFirstLine?: (line: string) => void
): Promise<string> {
	const program = lockedCopy(context);
	const child = spawn(program, args, {
		stdio: ['ignore', 'pipe', 'pipe'],
		cwd: context.cwd,
		env: environment(context)
	});
	let said = '';
	let complaint = '';
	child.stdout.setEncoding('utf8').on('data', (text: string) => {
		const hadFirstLine = said.includes('\n');
		said += text;
		if (!hadFirstLine && said.includes('\n')) onFirstLine?.(said.slice(0, said.indexOf('\n')));
	});
	child.stderr.setEncoding('utf8').on('data', (text: string) => (complaint += text));
	const code = await new Promise<number | null>((resolve, reject) => {
		child.on('error', reject);
		child.on('close', resolve);
	});
	if (code === 0) return said;
	if (code === NEEDS_A_YES) throw new NeedsYes(complaint.trim().split('\n').at(-1));
	const message = complaint.trim().replace(/^suede: /, '');
	throw new Error(message || `\`${program} ${args[0]}\` ended with code ${code}.`);
}
