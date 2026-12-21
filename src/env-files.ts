import { lstatSync, symlinkSync } from 'node:fs';
import { join, relative } from 'node:path';
import { run } from './exec.ts';

/** suede's own `.gitignore` env patterns, plus wrangler's local secrets file. */
const ENV_PATHSPECS = ['.env', '.env.*', '.dev.vars'];

/**
 * The checkout's root-level env files that git ignores and doesn't track, by name.
 * Anything else would show up as untracked wherever it's linked, and could be
 * committed.
 */
async function listEnvFiles(checkoutPath: string): Promise<string[]> {
	const output = await run(
		'git',
		['ls-files', '-z', '--others', '--ignored', '--exclude-standard', '--', ...ENV_PATHSPECS],
		checkoutPath
	);
	// Pathspec globs cross `/`, so `.env.*` also matches files inside a `.env.d/`.
	return output.split('\0').filter((path) => path !== '' && !path.includes('/'));
}

/**
 * Symlinks the main checkout's env files into a task worktree and returns the names it linked. One
 * that the worktree has already stays as it is. `git worktree add` checks out tracked files only, so
 * without this a task worktree starts with no secrets. Links are relative, so they survive the
 * project folder moving.
 */
export async function linkEnvFiles(mainPath: string, worktreePath: string): Promise<string[]> {
	const target = relative(worktreePath, mainPath);
	const missing = (await listEnvFiles(mainPath)).filter(
		(name) => !lstatSync(join(worktreePath, name), { throwIfNoEntry: false })
	);
	for (const name of missing) symlinkSync(join(target, name), join(worktreePath, name));
	return missing;
}
