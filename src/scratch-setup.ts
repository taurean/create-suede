/** What Vitest runs once, before all test files. */
import { mkdtempSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'tsdown';
import { BUILT_MACHINE, BUILT_PROGRAM, ScratchMachine } from './scratch-machine.ts';

const PACKAGE = fileURLToPath(new URL('..', import.meta.url));

/** What the bundle looks for beside its own folder. */
const BESIDE_IT = [
	'package.json',
	'node_modules',
	'bin',
	'machine',
	'plugin',
	'policy',
	'templates'
];

/** Bundles `suede` as the package has it, because it starts in about half the time that its source takes. */
async function bundle(): Promise<string> {
	const folder = mkdtempSync(join(tmpdir(), 'suede-package-'));
	for (const name of BESIDE_IT) symlinkSync(join(PACKAGE, name), join(folder, name));
	await build({ cwd: PACKAGE, outDir: join(folder, 'dist'), logLevel: 'error' });
	return folder;
}

export default async function buildOnce(): Promise<() => void> {
	const mac = new ScratchMachine();
	process.env[BUILT_MACHINE] = mac.root;
	const folder = await bundle();
	process.env[BUILT_PROGRAM] = join(folder, 'dist', 'suede.mjs');
	return () => {
		mac.remove();
		rmSync(folder, { recursive: true });
	};
}
