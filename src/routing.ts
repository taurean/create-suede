import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { constants } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

/** Both `src/` and the bundle in `dist/` sit one level below the package's root. */
const PACKAGE_ROOT = fileURLToPath(new URL('..', import.meta.url));
const LOCKED_COPY = '/usr/local/suede/bin/suede';
/** `bin/suede` writes this file into a folder it makes for `--root`. */
const ROOT_MARKER = '.suede-root';
const FROM_THE_PACKAGE = ['setup', 'update', 'lock'];

export interface CommandLine {
	/** The folder that stands in for the disk, from a leading `--root <dir>`. */
	root: string | undefined;
	args: string[];
}

export function takeRoot(argv: string[]): CommandLine {
	const [first, second, ...rest] = argv;
	if (first !== '--root') return { root: undefined, args: argv };
	if (!second) throw new Error('--root needs a folder: suede --root <dir> <command>');
	return { root: resolve(second), args: rest };
}

/**
 * Stops when `/usr/bin/python3` would only open macOS's offer to install the tools it is part of.
 * Another system has no `xcode-select`; there, Suede itself says that it needs a Mac.
 */
function requireCommandLineTools(): void {
	const { status, error } = spawnSync('xcode-select', ['--print-path'], { stdio: 'ignore' });
	if (error || status === 0) return;
	throw new Error(
		"Apple's Command Line Tools are not installed. Nothing was changed. Run `xcode-select --install`, then run this again."
	);
}

function suedeProgram({ root, args }: CommandLine): string[] {
	if (FROM_THE_PACKAGE.includes(args[0] ?? '')) {
		requireCommandLineTools();
		// The interpreter macOS ships, which Claude Code's guard hook also runs on.
		const program = ['/usr/bin/python3', join(PACKAGE_ROOT, 'bin', 'suede')];
		return root === undefined ? program : [...program, '--root', root];
	}
	const lockedCopy = join(root ?? '/', LOCKED_COPY);
	const isOurs = root === undefined || existsSync(join(root, ROOT_MARKER));
	if (!isOurs || !existsSync(lockedCopy)) {
		const where = root === undefined ? 'on this machine' : `in ${root}`;
		const setup = root === undefined ? 'suede setup' : `suede --root ${root} setup`;
		throw new Error(`Suede is not set up ${where}. Run \`${setup}\` to set it up.`);
	}
	return [lockedCopy];
}

/**
 * Hands a command to Suede itself, on this terminal, and returns its exit code. `setup`,
 * `update` and `lock` run from this package; the rest runs from the root-owned copy they make.
 */
export function runSuede(line: CommandLine): number {
	const [program = '', ...before] = suedeProgram(line);
	const { status, signal, error } = spawnSync(program, [...before, ...line.args], {
		stdio: 'inherit'
	});
	if (error) throw new Error(`Cannot run ${program}: ${error.message}`, { cause: error });
	return status ?? 128 + constants.signals[signal ?? 'SIGKILL'];
}
