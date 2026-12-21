/**
 * The host of a person's repositories, which is GitHub. Only this module knows the commands of `gh`,
 * its answers and GitHub's links. `plugin/scripts/suede/host.py` is the same for the locked copy.
 */
import { isInstalled, run } from './exec.ts';

export type Visibility = 'private' | 'public';

export interface Repository {
	name: string;
	/** What `clone` takes. */
	address: string;
}

export async function canCreateRemote(): Promise<boolean> {
	return isInstalled('gh');
}

/** Creates the GitHub repository, adds it as `origin`, and pushes `main`. */
export async function createRemote(
	projectDir: string,
	name: string,
	visibility: Visibility
): Promise<string> {
	await run(
		'gh',
		['repo', 'create', name, `--${visibility}`, '--source', projectDir, '--remote', 'origin'],
		projectDir
	);
	await run('git', ['push', '--quiet', '-u', 'origin', 'main'], projectDir);
	return (await run('gh', ['repo', 'view', '--json', 'url', '--jq', '.url'], projectDir)).trim();
}

export async function listRepositories(): Promise<Repository[]> {
	const said = await run('gh', ['repo', 'list', '--limit', '200', '--json', 'name,nameWithOwner']);
	const found = JSON.parse(said) as { name: string; nameWithOwner: string }[];
	return found.map(({ name, nameWithOwner }) => ({ name, address: nameWithOwner }));
}

/** `tide-clock` for `https://github.com/someone/tide-clock.git` and for `someone/tide-clock`. */
export function nameOf(address: string): string | undefined {
	const name = /([\w.-]+?)(?:\.git)?\/*$/.exec(address)?.[1];
	return address.startsWith('-') || name === undefined || /^\.+$/.test(name) ? undefined : name;
}

export async function clone(address: string, folder: string): Promise<void> {
	await run('gh', ['repo', 'clone', address, folder]);
}
