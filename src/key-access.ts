/**
 * Whether git may push to a new repository on Tangled. It goes there with the person's ssh key, which
 * may be on another account of theirs than the owner's. Only their yes gives that account access.
 */
import { askYesOrNo, Cancelled } from './ask.ts';
import type { Context } from './context.ts';
import { paint, sayDone, whileWorking } from './style.ts';
import * as tangled from './tangled-remote.ts';

export interface NewPlace {
	owner: tangled.Login;
	/** `<owner's handle>/<name>` */
	path: string;
	/** The project that moves there, whose git settings count; undefined for one that is not made yet. */
	checkout?: string;
	/** The command that comes here again. */
	again: string;
}

function keyTo({ handle }: tangled.Login): string {
	return `the key to ${handle}, signed in there as that account:\n  ${tangled.NEW_KEY_PAGE}`;
}

/** Stops when no account that the person is signed in as has the key, because then git cannot push. */
export async function findKey(context: Context, place: NewPlace): Promise<tangled.KeyHolder> {
	const { owner, path, checkout, again } = place;
	const key = await whileWorking('Asking Tangled about your ssh key', () =>
		tangled.keyHolder(context, owner, checkout)
	);
	if (key.state !== 'nobody') return key;
	throw new Error(
		`Nothing was made or changed. Tangled takes your ssh key for none of the accounts that you are signed in as, so git could not push to ${path}.\nAdd ${keyTo(owner)}\nIf it is on another account of yours, sign in as that one:\n  suede login <handle>\nIf your key's agent asked for your approval, give it next time.\nThen run this again:\n  ${again}`
	);
}

/** Asks whether `account` may read and push. Anything but a yes is an error with the message `otherwise`. */
async function askToLetIn(
	context: Context,
	account: tangled.Login,
	{ path }: NewPlace,
	{ why, otherwise }: { why: string; otherwise: string }
): Promise<void> {
	const agreed = await askYesOrNo(context, {
		message: `Let ${account.handle} read and push to ${path}? ${why}`,
		missing: otherwise
	}).catch((error: unknown) => {
		if (error instanceof Cancelled) return false;
		throw error;
	});
	if (!agreed) throw new Error(otherwise);
}

/** Before the repository is made: asks about the account that has the key, unless that is the owner. */
export async function agreeOnAccess(
	context: Context,
	place: NewPlace,
	key: tangled.KeyHolder
): Promise<void> {
	if (key.state !== 'another') return;
	const { handle } = key.account;
	const { owner, path, again } = place;
	const add = context.canAsk
		? 'Add'
		: `Run this in your own terminal, which asks whether ${handle} may push.\nOr add`;
	await askToLetIn(context, key.account, place, {
		why: `Your ssh key is on that account, not on ${owner.handle}.`,
		otherwise: `Nothing was made or changed. Your ssh key is on ${handle} and not on ${owner.handle}, so git could not push to ${path}.\n${add} ${keyTo(owner)}\nThen run this again:\n  ${again}`
	});
}

async function letIn(context: Context, account: tangled.Login, place: NewPlace): Promise<void> {
	const { handle } = account;
	const { path, checkout } = place;
	const access = tangled.accessPageOf(path);
	const outcome = await whileWorking(`Adding ${handle}`, () =>
		tangled.letIn(context, path, account, checkout)
	).catch((error: Error) => {
		throw new Error(
			`${tangled.pageOf(path)} was made and is still empty. ${handle} could not be let in: ${error.message}\nWho has access is at:\n  ${access}`,
			{ cause: error }
		);
	});
	if (outcome.state === 'added') {
		sayDone(`Added ${handle} as a collaborator, so that you can push with your ssh key`);
	} else if (outcome.state === 'removed') {
		console.log(
			`${paint('yellow', `Added ${handle} and removed it again:`)} git still may not push to ${path} with your ssh key.`
		);
	} else {
		console.log(
			`${paint('yellow', `${handle} still has access to ${path}:`)} git may not push there even so, and it could not be removed: ${outcome.why}\nRemove it at:\n  ${access}`
		);
	}
}

/**
 * Once the repository is made: lets in the account that was agreed on. A key that is on the owner and on
 * another account may count as the other's, which only a repository that is there can tell.
 */
export async function giveAccess(
	context: Context,
	place: NewPlace,
	key: tangled.KeyHolder
): Promise<void> {
	if (key.state === 'another') await letIn(context, key.account, place);
	if (key.state !== 'owner') return;
	const { path, checkout } = place;
	const account = await whileWorking('Trying whether you may push', () =>
		tangled.keyTakenAs(context, path, checkout)
	);
	if (!account) return;
	const { handle } = account;
	await askToLetIn(context, account, place, {
		why: `Tangled takes your ssh key as that account's, so git may not push yet.`,
		otherwise: `${tangled.pageOf(path)} was made and is still empty. Git may not push to it, because Tangled takes your ssh key as ${handle}'s. You can let ${handle} in at:\n  ${tangled.accessPageOf(path)}`
	});
	await letIn(context, account, place);
}
