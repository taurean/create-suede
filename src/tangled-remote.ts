/**
 * Tangled as the host of a person's repositories. Git goes there with their own ssh key. For the rest
 * the locked copy, which alone reads their logins, asks Tangled: `plugin/scripts/suede/on_tangled.py`.
 * Only this module knows Tangled's links and the form of its ids.
 */
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { Context } from './context.ts';
import { run } from './exec.ts';
import { RemoteFailure, runGit } from './git-access.ts';
import type { IssueLink, Visibility } from './host.ts';
import { askLocked } from './locked-copy.ts';

const SSH = 'git@tangled.org:';
const WEB = 'https://tangled.org';
/** Where a person adds an ssh key to the account that they are signed in to there. */
export const NEW_KEY_PAGE = `${WEB}/settings/keys/new`;
const URL = /^(\w+:\/\/)?([^@/]+@)?([\w-]+\.)*tangled\.(org|sh)(:|\/|$)/i;
/** An owner here is a handle, which has a dot; one on GitHub never has. */
const OWNER_AND_NAME = /^@?((?:[\w-]+\.)+[\w-]+\/[\w.-]+)$/;
/** `<owner>/<name>`, or the DID that a repository keeps for good, at the end of an address. */
const REPOSITORY = /(?:^|[:/])@?((?:[\w-]+\.)+[\w-]+\/[\w.-]+?|did:[^/]+)(?:\.git)?\/*$/;
const LINK = /^https?:\/\/[^/]+\/([^/]+\/[^/]+)\/(?:issues|pulls)\/([\w.~:-]+)(?:[/?#].*)?$/;
const KEY = /^(?:[2-7][2-7a-z]{12}|at:\/\/[^/]+\/[^/]+\/[^/]+)$/;

export interface Login {
	handle: string;
	did: string;
}

export interface Repository {
	/** `<owner's handle>/<name>` */
	path: string;
	url: string;
	hasSpindle: boolean;
	/** `public` or `private`, or a word that Suede does not know yet. */
	visibility: string;
}

export interface NewRepository {
	/** `<owner's handle>/<name>` */
	path: string;
	address: string;
	url: string;
	/** Why no CI runs for it yet, and what has it run; or null when it does. */
	ciTrouble: string | null;
}

/** Which account the person's ssh key is on. */
export type KeyHolder =
	| { state: 'owner' }
	| { state: 'another'; account: Login }
	/** None that they are signed in as. */
	| { state: 'nobody' }
	/** Tangled gave no clear answer. */
	| { state: 'unknown' };

/** What came of letting an account in. One that git did not need is removed again, or is `stuck` there. */
export type LetIn = { state: 'added' } | { state: 'removed' } | { state: 'stuck'; why: string };

async function ask<T>(context: Context, ...args: string[]): Promise<T> {
	return JSON.parse(await askLocked(context, ['on-tangled', ...args])) as T;
}

/** Every login that holds, the one that acts by default first; or an error that says how to get one. */
export async function logins(context: Context): Promise<[Login, ...Login[]]> {
	return (await ask<{ logins: [Login, ...Login[]] }>(context, 'logins')).logins;
}

/** The login of this account, which holds; or an error that says how to get it. */
export async function loginOf(context: Context, handle: string): Promise<Login> {
	return ask(context, 'login', handle);
}

/** `ada.example/demo`, or a DID, in an address or a page's link; undefined where neither is in it. */
export function repositoryIn(text: string): string | undefined {
	return isAddress(text) ? REPOSITORY.exec(text)?.[1] : undefined;
}

export function addressOf(path: string): string {
	return `${SSH}${path}`;
}

export function pageOf(path: string): string {
	return `${WEB}/${path}`;
}

export function settingsOf(path: string): string {
	return `${pageOf(path)}/settings`;
}

/** Where its owner lets others in. */
export function accessPageOf(path: string): string {
	return `${settingsOf(path)}/access`;
}

/** The repository, or undefined when there is none or it is private and not shown to the person. */
export async function lookUp(context: Context, named: string): Promise<Repository | undefined> {
	const found = await ask<{
		path: string;
		url: string;
		has_spindle: boolean;
		visibility: string;
	} | null>(context, 'look-up', named);
	if (!found) return undefined;
	const { path, url, has_spindle, visibility } = found;
	return { path, url, hasSpindle: has_spindle, visibility };
}

/** Each ref with its commit, as git gives them; undefined when git finds no repository there. */
export async function refsAt(address: string): Promise<Map<string, string> | undefined> {
	const said = await runGit('ls-remote', [address], { remote: address }).catch((error: Error) => {
		if (error instanceof RemoteFailure && error.reason === 'no such repository') return undefined;
		throw error;
	});
	if (said === undefined) return undefined;
	const pairs = said
		.split('\n')
		.map((line) => line.split('\t'))
		.filter((pair): pair is [string, string] => pair.length === 2);
	return new Map(pairs.map(([commit, ref]) => [ref, commit]));
}

/**
 * Stops when git cannot connect, or when there is a repository of this name. The person's ssh key may be on another
 * account of theirs, and git then does not show it a private one, so the login is asked too.
 */
export async function requireFree(
	context: Context,
	{ handle }: Login,
	name: string
): Promise<void> {
	const path = `${handle}/${name}`;
	if ((await refsAt(addressOf(path))) ?? (await lookUp(context, path))) {
		throw new Error(`You already have ${path} on Tangled`);
	}
}

/** Git itself says how an empty repository hashes, to whoever clones it. `tangled` does so only after a push. */
export async function objectFormatOf(address: string): Promise<string> {
	const scratch = await mkdtemp(join(tmpdir(), 'suede-tangled-'));
	try {
		await runGit('clone', ['--bare', address, scratch], { remote: address });
		return (await run('git', ['rev-parse', '--show-object-format'], scratch)).trim();
	} finally {
		await rm(scratch, { recursive: true, force: true });
	}
}

/** Makes an empty repository of the login's, with something to run its CI. Git may not be let in there yet. */
export async function createRepository(
	context: Context,
	{ handle }: Login,
	name: string,
	visibility: Visibility
): Promise<NewRepository> {
	const path = `${handle}/${name}`;
	const how = ['create', path, '--visibility', visibility];
	const made = await ask<{ url: string; ci_trouble: string | null }>(context, ...how);
	return { path, address: addressOf(path), url: made.url, ciTrouble: made.ci_trouble };
}

/** How a repository that was just made hashes, which the history that is pushed to it has to do too. */
export async function objectFormatOfNew({ address, url }: NewRepository): Promise<string> {
	return objectFormatOf(address).catch((error: Error) => {
		throw new Error(`Made ${url}, which is still empty. ${error.message}`, { cause: error });
	});
}

/** The project whose git settings may name an ssh command of its own. */
function from(checkout: string | undefined): string[] {
	return checkout === undefined ? [] : ['--from', checkout];
}

/** Asks about the owner first, and about the person's other accounts only when the key is not on that one. */
export async function keyHolder(
	context: Context,
	{ did }: Login,
	checkout?: string
): Promise<KeyHolder> {
	return ask(context, 'key-holder', did, ...from(checkout));
}

/** The other account that has the key too, when git may not push to the owner's new repository; else null. */
export async function keyTakenAs(
	context: Context,
	path: string,
	checkout?: string
): Promise<Login | null> {
	return ask(context, 'key-taken-as', path, ...from(checkout));
}

/** Lets an account of the person's push, and takes that back when git still may not. */
export async function letIn(
	context: Context,
	path: string,
	{ did }: Login,
	checkout?: string
): Promise<LetIn> {
	return ask(context, 'let-in', path, did, ...from(checkout));
}

/** Adds the repository to the project as `origin`, and pushes `main`. */
export async function pushFirst(projectDir: string, { address }: NewRepository): Promise<void> {
	await run('git', ['remote', 'add', 'origin', address], projectDir);
	await runGit('push', ['-u', 'origin', 'main'], { cwd: projectDir });
}

/** Lets an account push and merge. */
export async function invite(context: Context, path: string, did: string): Promise<void> {
	await ask(context, 'invite', path, did);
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
	if (path) return addressOf(path);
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

/** What CI says of a commit that was pushed. */
export interface Pipeline {
	link: string;
	/** `unknown` when CI was never told of this private repository; the link is where its owner does that. */
	state: 'running' | 'passed' | 'failed' | 'unknown';
	/** Of one that failed, such as `Suede checks`; null when its log names none. */
	failed_step: string | null;
}

/** The newest run that the push of this commit started, or null when there is none yet. */
export async function pipelineOf(
	context: Context,
	path: string,
	commit: string
): Promise<Pipeline | null> {
	return ask(context, 'pipeline', path, commit);
}
