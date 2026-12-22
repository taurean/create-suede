/**
 * Tangled as the host of a person's repositories, with their own login and ssh key. Only this module
 * knows the commands of `tangled`, its answers and Tangled's links. `plugin/scripts/suede/tangled.py`
 * is the same for the locked copy.
 */
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { run } from './exec.ts';
import { RemoteFailure, runGit } from './git-access.ts';
import type { IssueLink, Visibility } from './host.ts';

const SSH = 'git@tangled.org:';
/** Not the `repo.default-knot` of the person's settings: an older knot makes public what it is asked to keep private. */
const KNOT = 'knot1.tangled.sh';
const URL = /^(\w+:\/\/)?([^@/]+@)?([\w-]+\.)*tangled\.(org|sh)(:|\/|$)/i;
/** An owner here is a handle, which has a dot; one on GitHub never has. */
const OWNER_AND_NAME = /^@?((?:[\w-]+\.)+[\w-]+\/[\w.-]+)$/;
const LINK = /^https?:\/\/[^/]+\/([^/]+\/[^/]+)\/(?:issues|pulls)\/([\w.~:-]+)(?:[/?#].*)?$/;
const KEY = /^(?:[2-7][2-7a-z]{12}|at:\/\/[^/]+\/[^/]+\/[^/]+)$/;

const INSTALL =
	'`brew tap tangled/tap https://tangled.org/tangled.org/homebrew-tap && brew install tangled/tap/tangled`';
export const NOT_INSTALLED = `\`tangled\` is not installed. Install it with ${INSTALL}`;
const OFFLINE = 'Tangled could not be reached';
const SIGN_IN = (handle: string) => `Run \`tangled auth login ${handle}\``;
const NOT_SIGNED_IN = `Tangled was not asked: you are not signed in. ${SIGN_IN('<handle>')}`;
/** The first pattern that `tangled`'s words match decides. */
const FAILURES: [RegExp, (reason: string) => string][] = [
	[/not logged in|run `tangled auth login/i, () => NOT_SIGNED_IN],
	[
		/log in again|401 Unauthorized/i,
		(reason) => `Tangled refused your login: ${reason}. ${SIGN_IN('<handle>')}`
	],
	[
		/could not reach the server|error sending request|dns error|connection (refused|reset)/i,
		() => OFFLINE
	],
	[
		/403 Forbidden|only the owner/i,
		(reason) => `${reason}. Your account on Tangled may not do that there`
	]
];

/** Tangled makes private repositories only for accounts that it has invited. */
export class PrivateRefused extends Error {}

interface Login {
	handle: string;
	did: string;
}

export interface NewRepository {
	/** `<handle>/<name>`, as `tangled --repo` takes it. */
	path: string;
	address: string;
	url: string;
	/** How it hashes, which the history that is pushed to it has to do too. */
	objectFormat: string;
}

function failureFrom(said: string): Error {
	const lines = said
		.split('\n')
		.map((line) => line.trim())
		.filter(Boolean);
	const reason = (lines.find((line) => line.startsWith('Error: ')) ?? lines[0] ?? '')
		.replace(/^Error: /, '')
		.replace(/\.$/, '');
	const message = FAILURES.find(([pattern]) => pattern.test(reason))?.[1];
	return new Error(message?.(reason) ?? (reason || '`tangled` failed and gave no reason'));
}

/** What `tangled` answers as JSON. It exits with an error too when it lists a login that has ended. */
async function tangled(...args: string[]): Promise<unknown> {
	const env = {
		...process.env,
		NO_COLOR: '1',
		TANGLED_INTERACTIVE: 'never',
		TANGLED_HYPERLINKS: 'never'
	};
	const said = await run('tangled', [...args, '--template', 'json'], undefined, env).catch(
		({ cause }: Error) => {
			const { code, stdout, stderr } = cause as NodeJS.ErrnoException & Record<string, string>;
			if (code === 'ENOENT') throw new Error(`Tangled was not asked: ${NOT_INSTALLED}`, { cause });
			if (stdout?.trim()) return stdout;
			throw failureFrom(stderr ?? '');
		}
	);
	try {
		return JSON.parse(said);
	} catch (cause) {
		const start = said.trim().slice(0, 80) || 'it is empty';
		throw new Error(`Tangled's answer cannot be read: ${start}`, { cause });
	}
}

/** The login that `tangled` acts with, or an error that says how to get one. */
export async function signedIn(): Promise<Login> {
	const logins = (await tangled('auth', 'status')) as (Login & {
		current: boolean;
		status: string;
	})[];
	const login = logins.find(({ current }) => current);
	if (!login) throw new Error(NOT_SIGNED_IN);
	if (login.status === 'unreachable') throw new Error(OFFLINE);
	// It is `unknown` when Tangled answers and the account's own server does not.
	if (!['valid', 'unknown'].includes(login.status)) {
		throw new Error(
			`Tangled was not asked: your login has ended (${login.status}). ${SIGN_IN(login.handle)}`
		);
	}
	return login;
}

/** Stops when git cannot connect, or when there is a repository of this name. */
export async function requireFree({ handle }: Login, name: string): Promise<void> {
	const address = `${SSH}${handle}/${name}`;
	const isThere = await runGit('ls-remote', [address], { remote: address }).then(
		() => true,
		(error: Error) => {
			if (error instanceof RemoteFailure && error.reason === 'no such repository') return false;
			throw error;
		}
	);
	if (isThere) throw new Error(`You already have ${handle}/${name} on Tangled`);
}

/** Git itself says how an empty repository hashes, to whoever clones it. `tangled` does so only after a push. */
async function objectFormatOf(address: string): Promise<string> {
	const scratch = await mkdtemp(join(tmpdir(), 'suede-tangled-'));
	try {
		await runGit('clone', ['--bare', address, scratch], { remote: address });
		return (await run('git', ['rev-parse', '--show-object-format'], scratch)).trim();
	} finally {
		await rm(scratch, { recursive: true, force: true });
	}
}

/** Makes an empty repository of the person's. */
export async function createRepository(
	{ handle }: Login,
	name: string,
	visibility: Visibility
): Promise<NewRepository> {
	const how = ['--visibility', visibility, '--default-branch', 'main', '--knot', KNOT];
	const { url } = (await tangled('repo', 'create', name, ...how).catch((error: Error) => {
		throw visibility === 'private' && error.message.includes('403 Forbidden')
			? new PrivateRefused(error.message)
			: error;
	})) as { url: string };
	const path = `${handle}/${name}`;
	const address = `${SSH}${path}`;
	const objectFormat = await objectFormatOf(address).catch((error: Error) => {
		throw new Error(`Made ${url}, which is still empty. ${error.message}`, { cause: error });
	});
	return { path, address, url, objectFormat };
}

/** Adds the repository to the project as `origin`, and pushes `main`. */
export async function pushFirst(projectDir: string, { address }: NewRepository): Promise<void> {
	await run('git', ['remote', 'add', 'origin', address], projectDir);
	await runGit('push', ['-u', 'origin', 'main'], { cwd: projectDir });
}

/** The command that lets an account push and merge. */
export function invitation({ path }: NewRepository, account: string): string {
	return `tangled repo collaborator add ${account} --repo ${path}`;
}

export async function invite({ path }: NewRepository, did: string): Promise<void> {
	await tangled('repo', 'collaborator', 'add', did, '--repo', path);
}

export function isUrl(text: string): boolean {
	return URL.test(text);
}

export function isAddress(text: string): boolean {
	return OWNER_AND_NAME.test(text) || isUrl(text);
}

/** What git takes for `ada.example/demo`, for the address of its page, or for an address that git takes already. */
function gitAddress(text: string): string {
	const path = OWNER_AND_NAME.exec(text)?.[1];
	if (path) return `${SSH}${path}`;
	return /^\w+:\/\/|:/.test(text) ? text : `https://${text}`;
}

export async function clone(repository: string, folder: string): Promise<void> {
	const address = gitAddress(repository);
	await runGit('clone', [address, folder], { remote: address });
}

export function linkIn(text: string): IssueLink | undefined {
	const [, repository, key] = LINK.exec(text) ?? [];
	return repository && key ? { repository, key } : undefined;
}

/** A record's key, such as `3lzqk22222223`, or its whole AT-URI. */
export function isKey(text: string): boolean {
	return KEY.test(text);
}
