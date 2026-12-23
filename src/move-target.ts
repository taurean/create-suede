/** The repository on Tangled that a project moves to, and whether it can take the project's history. */
import { askText, choose } from './ask.ts';
import type { Context } from './context.ts';
import { run } from './exec.ts';
import { findKey, type NewPlace } from './key-access.ts';
import type { Project } from './projects.ts';
import * as tangled from './tangled-remote.ts';

export interface Target {
	/** `<owner's handle>/<name>` */
	path: string;
	url: string;
	address: string;
	/** The person's login that owns it, or undefined when it is someone else's, such as an organisation's. */
	owner: tangled.Login | undefined;
	isNew: boolean;
	/** Of a new one: where it goes, and which account the person's ssh key is on. */
	access: { place: NewPlace; key: tangled.KeyHolder } | undefined;
	visibility: string;
	hasSpindle: boolean;
	/** Each ref that it has, with its commit. */
	refs: Map<string, string>;
}

const TAGS = 'refs/tags/';

/** Where the person wants the project, when neither they nor a stopped run said so. */
async function askPath(
	context: Context,
	{ name }: Project,
	logins: tangled.Login[]
): Promise<string> {
	const missing = `suede move needs the repository on Tangled: suede move ${name} <owner>/<name>`;
	const chosen = await choose<string | undefined>(context, {
		message: `Move ${name} where on Tangled?`,
		missing,
		options: [
			...logins.map(({ handle }) => ({
				value: `${handle}/${name}`,
				label: `${handle}/${name}`
			})),
			{ value: undefined, label: 'Another repository' }
		]
	});
	return (
		chosen ??
		askText(context, {
			message: 'Which one?',
			placeholder: `ada.example/${name}`,
			missing,
			validate: (typed) =>
				tangled.repositoryIn(typed) ? undefined : 'Type <owner>/<name>, such as ada.example/demo.'
		})
	);
}

/** Asks about the key before git goes there, because git does not say what to do about one that is refused. */
async function findAccess(
	context: Context,
	{ name, checkout }: Project,
	{ owner, path }: { owner: tangled.Login; path: string }
) {
	const place = { owner, path, checkout, again: `suede move ${name} ${path}` };
	return { place, key: await findKey(context, place) };
}

/**
 * Finds the repository, or sees that it can be made. Changes nothing. `whyPrivate` says why the project counts as
 * private, and is undefined for a public one.
 */
export async function findTarget(
	context: Context,
	project: Project,
	wanted: string | undefined,
	whyPrivate: string | undefined
): Promise<Target> {
	const logins = await tangled.logins(context);
	const named = wanted ?? (await askPath(context, project, logins));
	const repository = tangled.repositoryIn(named);
	if (!repository) {
		throw new Error(
			`${named} is not a repository on Tangled, such as ada.example/${project.name}.`
		);
	}
	const found = await tangled.lookUp(context, repository);
	const path = found?.path ?? repository;
	const address = tangled.addressOf(path);
	const owner = logins.find(({ handle }) => handle === path.split('/')[0]);
	const access = !found && owner ? await findAccess(context, project, { owner, path }) : undefined;
	const refs = await tangled.refsAt(address);
	if (found) {
		if (whyPrivate !== undefined && found.visibility !== 'private') {
			throw new Error(
				`${path} is ${found.visibility} on Tangled, and ${whyPrivate}. Nothing was changed. Move ${project.name} to a new repository, which will be private, or to a private one:\n  suede move ${project.name} <owner>/<name>`
			);
		}
		if (!refs) {
			const access = `under Settings → Access, at ${tangled.accessPageOf(path)}`;
			const next = owner
				? `Let that account in ${access}, or add this Mac's key to @${owner.handle} at ${tangled.NEW_KEY_PAGE}.`
				: `Its owner lets that account in ${access}.`;
			throw new Error(
				`Tangled shows ${path} to you, but git does not reach it with your ssh key, so the key is probably on an account that may not read it. Nothing was changed. ${next} Then run this again:\n  suede move ${project.name} ${path}`
			);
		}
		return { ...found, address, owner, isNew: false, access, refs };
	}
	if (refs) {
		const { handle } = owner ?? logins[0];
		throw new Error(
			`Git reaches ${path} with your ssh key, but Tangled does not show it to you as @${handle}. Nothing was changed. Sign in as an account that may see it, then run this again:\n  suede login <handle>\n  suede move ${project.name} ${path}`
		);
	}
	if (!owner) {
		const [handle] = path.split('/');
		throw new Error(
			`There is no ${path} on Tangled that you can see, and you are not signed in as ${handle} to make it. Nothing was changed. Sign in as ${handle}, then run this again:\n  suede login ${handle}\n  suede move ${project.name} ${path}`
		);
	}
	const url = tangled.pageOf(path);
	const visibility = whyPrivate === undefined ? 'public' : 'private';
	const known = { path, url, address, owner, access };
	return { ...known, isNew: true, visibility, hasSpindle: true, refs: new Map() };
}

async function succeeds(checkout: string, args: string[]): Promise<boolean> {
	return run('git', args, checkout).then(
		() => true,
		() => false
	);
}

/** Stops when the two hash differently, because git cannot push from one to the other. */
export async function requireSameHashes(
	{ checkout, name }: Project,
	path: string,
	theirs: string
): Promise<void> {
	const ours = (await run('git', ['rev-parse', '--show-object-format'], checkout)).trim();
	if (ours === theirs) return;
	throw new Error(
		`${path} hashes with ${theirs} and ${name} with ${ours}, so git cannot push from one to the other. Nothing was pushed. Move ${name} to another repository.`
	);
}

/** Stops unless `commit` can go to the repository's base branch, and the tags beside its own, without force. */
export async function requireRoomFor(
	{ checkout, name, base }: Project,
	{ path, address, isNew, refs }: Target,
	commit: string
): Promise<void> {
	if (isNew) return;
	const [any] = refs.values();
	const format = any
		? any.length === 64
			? 'sha256'
			: 'sha1'
		: await tangled.objectFormatOf(address);
	await requireSameHashes({ checkout, name } as Project, path, format);
	const refuse = (why: string) => {
		throw new Error(
			`${path} already holds other history: ${why}. Nothing was pushed. Move ${name} to an empty repository, or to a new one.`
		);
	};
	const head = refs.get(`refs/heads/${base}`);
	const [branch] = [...refs.keys()].filter((ref) => ref.startsWith('refs/heads/'));
	if (!head && branch) refuse(`it has ${branch.replace('refs/heads/', '')} and no ${base}`);
	if (head && !(await succeeds(checkout, ['merge-base', '--is-ancestor', head, commit]))) {
		refuse(`${name} does not have ${head.slice(0, 7)}, the last commit of its ${base}`);
	}
	const mine = await tagsOf(checkout);
	const other = [...mine].find(([ref, id]) => refs.has(ref) && refs.get(ref) !== id);
	if (other) refuse(`its tag ${other[0].slice(TAGS.length)} is another one`);
}

/** Each tag of the project, as the full name of its ref, with what it points to. */
export async function tagsOf(checkout: string): Promise<Map<string, string>> {
	const said = await run(
		'git',
		['for-each-ref', '--format=%(refname) %(objectname)', TAGS],
		checkout
	);
	const pairs = said.split('\n').filter(Boolean);
	return new Map(pairs.map((line) => line.split(' ') as [string, string]));
}
