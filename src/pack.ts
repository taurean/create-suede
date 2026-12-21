import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { run } from './exec.ts';

/**
 * The files `suede update` copies to the root-owned copy, as paths from the top of the
 * package. bin/suede reads this list, so a file lost in a broken download is noticed.
 */
const FILE_LIST = 'dist/suede-files.json';

/** The files npm would pack from `root`, as paths from its top. */
async function packedFiles(root: string): Promise<string[]> {
	const output = await run('npm', ['pack', '--dry-run', '--json', '--ignore-scripts'], root);
	const packages = Object.values(JSON.parse(output) as { files: { path: string }[] }[]);
	return packages.flatMap(({ files }) => files.map(({ path }) => path));
}

/** npm packs whatever lies in the folders that `files` names, so git says what belongs there. */
async function untrackedFiles(root: string, packed: string[]): Promise<string[]> {
	const tracked = new Set((await run('git', ['ls-files', '-z'], root)).split('\0'));
	return packed.filter((path) => !path.startsWith('dist/') && !tracked.has(path));
}

/** npm's `prepack` step, after the build. */
async function prepack(root: string): Promise<void> {
	const packed = await packedFiles(root);
	const untracked = await untrackedFiles(root, packed);
	if (untracked.length > 0) {
		throw new Error(
			`Not packed: git does not track ${untracked.join(', ')}. Commit or delete, then pack again.`
		);
	}
	const copied = packed.filter((path) => path.includes('/') && !path.startsWith('dist/'));
	writeFileSync(join(root, FILE_LIST), `${JSON.stringify(copied, null, '\t')}\n`);
}

await prepack(process.cwd()).catch((error: Error) => {
	console.error(error.message);
	process.exitCode = 1;
});
