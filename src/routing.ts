import { spawnSync } from 'node:child_process';
import { constants } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

/** Both `src/` and the bundle in `dist/` sit one level below the package's root. */
const PACKAGE_ROOT = fileURLToPath(new URL('..', import.meta.url));

interface CommandLine {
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

/** Runs `setup`, `update` or `lock` of this package, on this terminal, and returns its exit code. */
export function runFromPackage({ root, args }: CommandLine): number {
	requireCommandLineTools();
	// The interpreter macOS ships, which Claude Code's guard hook also runs on.
	const program = '/usr/bin/python3';
	const place = root === undefined ? [] : ['--root', root];
	const { status, signal, error } = spawnSync(
		program,
		[join(PACKAGE_ROOT, 'bin', 'suede'), ...place, ...args],
		{ stdio: 'inherit' }
	);
	if (error) throw new Error(`Cannot run ${program}: ${error.message}`, { cause: error });
	return status ?? 128 + constants.signals[signal ?? 'SIGKILL'];
}
