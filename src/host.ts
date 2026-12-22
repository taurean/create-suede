/**
 * The two hosts that a project can be on, GitHub and Tangled, and which of them is meant.
 * `plugin/scripts/suede/host_choice.py` tells it by the same rule for the locked copy.
 */
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { run } from './exec.ts';
import * as github from './remote.ts';
import * as tangled from './tangled-remote.ts';

export type Host = 'Tangled' | 'GitHub';
export type Visibility = 'private' | 'public';

/** An issue or a pull request in a link. */
export interface IssueLink {
	/** `<owner>/<name>` */
	repository: string;
	key: string;
}

/** How `host` in suede.json names each, and `--host`. */
export const HOSTS: Record<string, Host> = { tangled: 'Tangled', github: 'GitHub' };
/** Why a project without issues has none. */
export const NO_REMOTE = 'has no GitHub or Tangled remote';

export async function origins(folder: string): Promise<string[]> {
	const asked = [
		['config', '--get', 'remote.origin.url'],
		['remote', 'get-url', 'origin']
	].map((question) =>
		run('git', question, folder).then(
			(address) => address.trim(),
			() => ''
		)
	);
	return (await Promise.all(asked)).filter(Boolean);
}

/** The `host` in the suede.json of the main checkout decides, else the address of `origin`, else it is GitHub. */
export async function hostOf(folder: string): Promise<Host> {
	const common = ['rev-parse', '--path-format=absolute', '--git-common-dir'];
	const contract = join(dirname((await run('git', common, folder)).trimEnd()), 'suede.json');
	const { host } = existsSync(contract)
		? (JSON.parse(readFileSync(contract, 'utf8')) as { host?: string })
		: {};
	if (host === undefined) {
		return (await origins(folder)).some(tangled.isUrl) ? 'Tangled' : 'GitHub';
	}
	const chosen = Object.hasOwn(HOSTS, host) ? HOSTS[host] : undefined;
	if (!chosen) {
		throw new Error(`\`host\` in suede.json is '${host}', and can be 'github' or 'tangled'`);
	}
	return chosen;
}

/** `tide-clock` for `https://github.com/someone/tide-clock.git` and for `someone/tide-clock`. */
export function nameOf(address: string): string | undefined {
	const name = /([\w.-]+?)(?:\.git)?\/*$/.exec(address)?.[1];
	return address.startsWith('-') || name === undefined || /^\.+$/.test(name) ? undefined : name;
}

/** For a repository that a person names, as an address or as `<owner>/<name>`. */
export function isOnTangled(repository: string): boolean {
	return tangled.isAddress(repository);
}

export async function clone(address: string, folder: string): Promise<void> {
	await (isOnTangled(address) ? tangled : github).clone(address, folder);
}

/** The `12` that a person means with `12` or `#12`, or the key or the AT-URI that they gave. */
export function issueIn(text: string): string | undefined {
	const typed = text.trim();
	return /^#?(\d+)$/.exec(typed)?.[1] ?? (tangled.isKey(typed) ? typed : undefined);
}

export function linkIn(text: string): IssueLink | undefined {
	return github.linkIn(text.trim()) ?? tangled.linkIn(text.trim());
}

/** The key in the link of an issue of the project in `checkout`, and any other text as it is. */
export async function withoutLink(checkout: string, text: string): Promise<string> {
	const link = linkIn(text);
	if (!link) return text;
	const repository = link.repository.replace(/^@/, '').replaceAll('.', '\\.');
	const end = new RegExp(`[/:]@?${repository}(\\.git)?/?$`, 'i');
	return (await origins(checkout)).some((address) => end.test(address)) ? link.key : text;
}
