import { run } from './exec.ts';

const ADD_BATCH_SIZE = 200;

/** `objectFormat` is how the repository has to hash; without it, git's own settings decide. */
export async function initRepository(cwd: string, objectFormat?: string): Promise<void> {
	const format = objectFormat === undefined ? [] : [`--object-format=${objectFormat}`];
	await run('git', ['init', '--quiet', '--initial-branch=main', ...format], cwd);
}

/** Stages an explicit file list. Never `git add .`: the list is the contract. */
export async function stageFiles(cwd: string, files: string[]): Promise<void> {
	for (let start = 0; start < files.length; start += ADD_BATCH_SIZE) {
		await run('git', ['add', '--', ...files.slice(start, start + ADD_BATCH_SIZE)], cwd);
	}
}

/** The first commit of a new project. Suede's hook is there already, and would stop it on a Mac without gitleaks. */
export async function commitTemplate(cwd: string, message: string): Promise<void> {
	await run('git', ['commit', '--quiet', '--no-verify', '-m', message], cwd);
}

export async function hasOrigin(cwd: string): Promise<boolean> {
	const remotes = await run('git', ['remote'], cwd);
	return remotes.split('\n').includes('origin');
}

export async function isDirty(path: string): Promise<boolean> {
	return (await run('git', ['status', '--porcelain'], path)).trim() !== '';
}
