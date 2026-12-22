/**
 * GitHub as the host of a person's repositories. Only this module knows the commands of `gh`, its
 * answers and GitHub's links. `plugin/scripts/suede/github.py` is the same for the locked copy.
 */
import { readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { run } from './exec.ts';
import { attempt, failureOf, LIMITS, runGit } from './git-access.ts';
import type { IssueLink, Visibility } from './host.ts';

export interface Repository {
	name: string;
	/** What `clone` takes. */
	address: string;
}

export const NOT_INSTALLED = '`gh` is not installed. Install it with `brew install gh`';
const LINK = /^https:\/\/[^/]+\/([^/]+\/[^/]+)\/(?:pull|issues)\/(\d+)(?:[/?#].*)?$/;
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
			? new Error(`GitHub was not asked: ${NOT_INSTALLED}`, { cause })
			: failureFrom((cause as { stderr: string }).stderr);
	});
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

async function ask(args: string[], fields: string, cwd?: string): Promise<unknown> {
	const said = await gh([...args, '--json', fields], cwd);
	try {
		return JSON.parse(said);
	} catch (cause) {
		const start = said.trim().slice(0, 80) || 'it is empty';
		throw new Error(`GitHub's answer cannot be read: ${start}`, { cause });
	}
}

export async function listRepositories(): Promise<Repository[]> {
	const found = (await ask(['repo', 'list', '--limit', '200'], 'name,nameWithOwner')) as {
		name: string;
		nameWithOwner: string;
	}[];
	return found.map(({ name, nameWithOwner }) => ({ name, address: nameWithOwner }));
}

/** An open issue or pull request. */
export interface Open {
	number: number;
	title: string;
	url: string;
}

/** What a project has on GitHub besides its code. */
export interface OpenThere {
	pullRequests: Open[];
	issues: Open[];
}

/** The page of the project in `folder`, and whether anyone can see it. */
export async function pageOf(folder: string): Promise<{ url: string; isPublic: boolean }> {
	const { url, visibility } = (await ask(['repo', 'view'], 'url,visibility', folder)) as {
		url: string;
		visibility: string;
	};
	return { url, isPublic: visibility === 'PUBLIC' };
}

async function listOpen(kind: 'issue' | 'pr', folder: string): Promise<Open[]> {
	const which = [kind, 'list', '--state', 'open', '--limit', '1000'];
	return ask(which, 'number,title,url', folder).catch((error: Error) => {
		if (/has disabled issues/.test(error.message)) return [];
		throw error;
	}) as Promise<Open[]>;
}

/** The open pull requests and issues of the project in `folder`. */
export async function openOn(folder: string): Promise<OpenThere> {
	const [pullRequests, issues] = await Promise.all([
		listOpen('pr', folder),
		listOpen('issue', folder)
	]);
	return { pullRequests, issues };
}

export function linkIn(text: string): IssueLink | undefined {
	const [, repository, key] = LINK.exec(text) ?? [];
	return repository && key ? { repository, key } : undefined;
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
		throw isMissing(error)
			? new Error(`GitHub was not asked: ${NOT_INSTALLED}`, { cause: error })
			: error;
	});
	if (ran.succeeded) return;
	const started = ran.events.find(({ argv }) => argv?.includes('clone'))?.argv;
	if (started) {
		throw failureOf('clone', address, started[started.indexOf(folder) - 1] as string, ran);
	}
	throw ran.silent === undefined ? failureFrom(ran.lines.join('\n')) : new Error(OFFLINE);
}
