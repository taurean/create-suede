/**
 * The host of a person's repositories, which is GitHub. Only this module knows the commands of `gh`,
 * its answers and GitHub's links. `plugin/scripts/suede/github.py` is the same for the locked copy.
 */
import { readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { isInstalled, run } from './exec.ts';
import { attempt, failureOf, LIMITS, runGit } from './git-access.ts';

export type Visibility = 'private' | 'public';

export interface Repository {
	name: string;
	/** What `clone` takes. */
	address: string;
}

const NOT_INSTALLED =
	'GitHub was not asked: `gh` is not installed. Install it with `brew install gh`';
const OFFLINE = 'GitHub could not be reached';
/** `gh`'s warnings and its update notice, which can come before the error. */
const NOT_A_REASON =
	/^(\w+ )?warning:|^A new release of gh is available:|^To upgrade, run:|^https:\/\/github\.com\/cli\/cli\/releases\//i;
/** The first pattern that `gh`'s words match decides. A repository's name in them has no space. */
const FAILURES: [RegExp, (reason: string) => string][] = [
	[
		/error connecting to|could not resolve host|dial tcp|no such host|network is unreachable|connection (refused|reset)|(i\/o|handshake) timeout|client\.timeout exceeded|deadline exceeded/i,
		() => OFFLINE
	],
	[
		/gh auth login|bad credentials|HTTP 401/i,
		() => 'GitHub was not asked: `gh` is not signed in. Run `gh auth login`'
	],
	[
		/could not resolve to a repository|HTTP 40[34]|resource not accessible|must have \w+ rights|does not have (the correct )?permission|SAML enforcement/i,
		(reason) =>
			`${reason.replace(/\.$/, '')}. Your account on GitHub has no access to it, or it is not there`
	]
];

function failureFrom(said: string): Error {
	const lines = said
		.split('\n')
		.map((line) => line.trim())
		.filter(Boolean);
	const reason =
		lines.find((line) => !NOT_A_REASON.test(line)) ?? lines[0] ?? '`gh` failed and gave no reason';
	const message = FAILURES.find(([pattern]) => pattern.test(said))?.[1];
	return new Error(message ? message(reason) : reason);
}

function isMissing(error: unknown): boolean {
	return (error as NodeJS.ErrnoException).code === 'ENOENT';
}

async function gh(args: string[], cwd?: string): Promise<string> {
	return run('gh', args, cwd).catch(({ cause }: Error) => {
		throw isMissing(cause)
			? new Error(NOT_INSTALLED, { cause })
			: failureFrom((cause as { stderr: string }).stderr);
	});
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
	await gh(
		['repo', 'create', name, `--${visibility}`, '--source', projectDir, '--remote', 'origin'],
		projectDir
	);
	await runGit('push', ['-u', 'origin', 'main'], { cwd: projectDir });
	return (await gh(['repo', 'view', '--json', 'url', '--jq', '.url'], projectDir)).trim();
}

export async function listRepositories(): Promise<Repository[]> {
	const said = await gh(['repo', 'list', '--limit', '200', '--json', 'name,nameWithOwner']);
	let found: { name: string; nameWithOwner: string }[];
	try {
		found = JSON.parse(said);
	} catch (cause) {
		const start = said.trim().slice(0, 80) || 'it is empty';
		throw new Error(`GitHub's answer cannot be read: ${start}`, { cause });
	}
	return found.map(({ name, nameWithOwner }) => ({ name, address: nameWithOwner }));
}

/** `tide-clock` for `https://github.com/someone/tide-clock.git` and for `someone/tide-clock`. */
export function nameOf(address: string): string | undefined {
	const name = /([\w.-]+?)(?:\.git)?\/*$/.exec(address)?.[1];
	return address.startsWith('-') || name === undefined || /^\.+$/.test(name) ? undefined : name;
}

/** The size of what git has fetched into a new clone so far. */
function packsIn(folder: string): number {
	const packs = join(folder, '.git', 'objects', 'pack');
	try {
		return readdirSync(packs)
			.map((name) => statSync(join(packs, name), { throwIfNoEntry: false })?.size ?? 0)
			.reduce((sum, size) => sum + size, 0);
	} catch (error) {
		if (isMissing(error)) return 0;
		throw error;
	}
}

export async function clone(address: string, folder: string): Promise<void> {
	const ran = await attempt('gh', ['repo', 'clone', address, folder], {
		stall: LIMITS.withoutProgress,
		growing: () => packsIn(folder)
	}).catch((error: Error) => {
		throw isMissing(error) ? new Error(NOT_INSTALLED, { cause: error }) : error;
	});
	if (ran.succeeded) return;
	const started = ran.events.find(({ argv }) => argv?.includes('clone'))?.argv;
	if (started) {
		throw failureOf('clone', address, started[started.indexOf(folder) - 1] as string, ran);
	}
	throw ran.silent === undefined ? failureFrom(ran.lines.join('\n')) : new Error(OFFLINE);
}
