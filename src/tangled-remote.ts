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
import type { IssueLink } from './host.ts';

const SSH = 'git@tangled.org:';
/** Not the `repo.default-knot` of the person's settings: an older knot makes public what it is asked to keep private. */
const KNOT = 'knot1.tangled.sh';
/** Tangled's own, which runs a repository's CI. Without one that a repository names, nothing does. */
const SPINDLE = 'did:web:spindle.tangled.network';
const WEB = 'https://tangled.org';
const URL = /^(\w+:\/\/)?([^@/]+@)?([\w-]+\.)*tangled\.(org|sh)(:|\/|$)/i;
/** An owner here is a handle, which has a dot; one on GitHub never has. */
const OWNER_AND_NAME = /^@?((?:[\w-]+\.)+[\w-]+\/[\w.-]+)$/;
/** `<owner>/<name>`, or the DID that a repository keeps for good, at the end of an address. */
const REPOSITORY = /(?:^|[:/])@?((?:[\w-]+\.)+[\w-]+\/[\w.-]+?|did:[^/]+)(?:\.git)?\/*$/;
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

export const NO_PRIVATE = "Tangled's command line cannot work with private repositories yet";

export interface Login {
	handle: string;
	did: string;
	/** Whether `tangled` acts with it when nothing else is said. */
	current: boolean;
}

/** A repository on Tangled that anyone can see. */
export interface Repository {
	/** `<owner's handle>/<name>` */
	path: string;
	url: string;
	hasSpindle: boolean;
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

/** What `tangled` prints. It exits with an error too when it lists a login that has ended. */
async function say(args: string[]): Promise<string> {
	const env = {
		...process.env,
		NO_COLOR: '1',
		TANGLED_INTERACTIVE: 'never',
		TANGLED_HYPERLINKS: 'never'
	};
	return run('tangled', args, undefined, env).catch(({ cause }: Error) => {
		const { code, stdout, stderr } = cause as NodeJS.ErrnoException & Record<string, string>;
		if (code === 'ENOENT') throw new Error(`Tangled was not asked: ${NOT_INSTALLED}`, { cause });
		if (stdout?.trim()) return stdout;
		throw failureFrom(stderr ?? '');
	});
}

async function tangled(...args: string[]): Promise<unknown> {
	const said = await say([...args, '--template', 'json']);
	try {
		return JSON.parse(said);
	} catch (cause) {
		const start = said.trim().slice(0, 80) || 'it is empty';
		throw new Error(`Tangled's answer cannot be read: ${start}`, { cause });
	}
}

type Status = Login & { status: string };

async function statuses(): Promise<Status[]> {
	return (await tangled('auth', 'status')) as Status[];
}

/** It is `unknown` when Tangled answers and the account's own server does not. */
function holds({ status }: Status): boolean {
	return ['valid', 'unknown'].includes(status);
}

/** Every login that holds, the one that `tangled` acts with first; or an error that says how to get one. */
export async function logins(): Promise<[Login, ...Login[]]> {
	const all = await statuses();
	const login = all.find(({ current }) => current);
	if (!login) throw new Error(NOT_SIGNED_IN);
	if (login.status === 'unreachable') throw new Error(OFFLINE);
	if (!holds(login)) {
		throw new Error(
			`Tangled was not asked: your login has ended (${login.status}). ${SIGN_IN(login.handle)}`
		);
	}
	return [login, ...all.filter((other) => holds(other) && !other.current)];
}

export async function signedIn(): Promise<Login> {
	return (await logins())[0];
}

/** What a command needs besides to act with a login that is not the current one. */
function as({ handle, current }: Login): string[] {
	return current ? [] : ['--user', handle];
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

/** The repository, or undefined when there is none or it is private: `tangled` cannot tell these apart. */
export async function lookUp(named: string): Promise<Repository | undefined> {
	const found = (await tangled('repo', 'view', '--repo', named).catch((error: Error) => {
		if (/ was not found$|404 Not Found/.test(error.message)) return undefined;
		throw error;
	})) as { ownerHandle: string; name: string; url: string; spindle: string | null } | undefined;
	return (
		found && {
			path: `${found.ownerHandle}/${found.name}`,
			url: found.url,
			hasSpindle: found.spindle !== null
		}
	);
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

/** Stops when git cannot connect, or when there is a repository of this name. */
export async function requireFree({ handle }: Login, name: string): Promise<void> {
	const address = `${SSH}${handle}/${name}`;
	if (await refsAt(address)) throw new Error(`You already have ${handle}/${name} on Tangled`);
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

/** Makes an empty public repository of the login's, with something to run its CI. */
export async function createRepository(login: Login, name: string): Promise<NewRepository> {
	const how = ['--visibility', 'public', '--default-branch', 'main', '--knot', KNOT];
	const { url } = (await tangled(
		...['repo', 'create', name, ...how, '--spindle', SPINDLE, ...as(login)]
	)) as { url: string };
	const path = `${login.handle}/${name}`;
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
export function invitation(path: string, account: string): string {
	return `tangled repo collaborator add ${account} --repo ${path}`;
}

export async function invite(path: string, did: string, owner: Login): Promise<void> {
	await tangled('repo', 'collaborator', 'add', did, '--repo', path, ...as(owner));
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

/** What CI says of a commit that was pushed. */
export interface Pipeline {
	link: string;
	state: 'running' | 'passed' | 'failed';
	/** Of one that failed, such as `Suede checks`; undefined when its log names none. */
	failedStep?: string;
}

interface Workflow {
	id: string;
	name: string;
	status: string;
}

/** The first step in a workflow's log that did not end well. */
async function failedStep(path: string, pipeline: string, workflow: string) {
	const how = ['--json', '--repo', path, '--pipeline', pipeline, workflow];
	const frames = (await say(['pipeline', 'logs', ...how]))
		.split('\n')
		.filter(Boolean)
		.map((line) => JSON.parse(line) as { content?: string; outcome?: string });
	return frames.find(({ outcome }) => outcome !== undefined && outcome !== 'success')?.content;
}

/** The newest run that the push of this commit started, or undefined when there is none yet. */
export async function pipelineOf(path: string, commit: string): Promise<Pipeline | undefined> {
	const which = ['--repo', path, '--revision', commit, '--trigger', 'push', '--limit', '1'];
	const [run] = (await tangled('pipeline', 'list', ...which)) as {
		id: string;
		workflows: Workflow[];
	}[];
	if (!run) return undefined;
	const page = `${pageOf(path)}/pipelines/${run.id}`;
	const linkTo = ({ id }: Workflow) => `${page}/workflow/${id}`;
	const running = run.workflows.find(({ status }) =>
		['pending', 'running', 'blocked'].includes(status)
	);
	if (running) return { link: linkTo(running), state: 'running' };
	const failed = run.workflows.find(({ status }) => status !== 'success');
	if (!failed) return { link: page, state: 'passed' };
	return {
		link: linkTo(failed),
		state: 'failed',
		failedStep: await failedStep(path, run.id, failed.name)
	};
}
