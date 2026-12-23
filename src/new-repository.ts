/** Where the repository of a new project goes: on Tangled, on GitHub, or nowhere yet. */
import { basename } from 'node:path';
import type { Flags } from './args.ts';
import { choose, requireSomeoneToAsk } from './ask.ts';
import type { Context } from './context.ts';
import { isInstalled } from './exec.ts';
import { HOSTS, type Host, type Visibility } from './host.ts';
import { requireCurrent } from './locked-copy.ts';
import type { Overview } from './projects.ts';
import * as github from './remote.ts';
import { paint, sayDone, whileWorking } from './style.ts';
import * as tangled from './tangled-remote.ts';

/** Where a repository can be made: on GitHub, or on Tangled under one of the person's accounts there. */
type Offer = { host: 'GitHub' } | { host: 'Tangled'; owner: tangled.Login };
type Place = Offer & { visibility: Visibility };

/** Every offer of the host, or an error that says why a repository cannot be made there now. */
async function offersOn(context: Context, host: Host): Promise<Offer[]> {
	if (host === 'GitHub') {
		if (!(await isInstalled('gh'))) throw new Error(github.NOT_INSTALLED);
		return [{ host }];
	}
	requireCurrent(context);
	return (await tangled.logins(context)).map((owner) => ({ host, owner }));
}

/** What `--host` and `--owner` leave to choose from, or undefined without either. */
export async function readOffers(
	context: Context,
	{ host, owner }: Flags
): Promise<Offer[] | undefined> {
	const named = Object.hasOwn(HOSTS, String(host)) ? HOSTS[String(host)] : undefined;
	if (host !== undefined && !named) throw new Error('invalid --host: use tangled or github');
	if (owner !== undefined) {
		if (named === 'GitHub') {
			throw new Error('--owner only applies to Tangled. Leave it out, or use --host tangled');
		}
		requireCurrent(context);
		const login = await tangled.loginOf(context, String(owner).replace(/^@/, ''));
		return [{ host: 'Tangled', owner: login }];
	}
	if (!named) return undefined;
	const offers = await offersOn(context, named);
	if (offers.length > 1) requireSomeoneToAsk(context, whichOwner(offers));
	return offers;
}

function whichOwner(offers: Offer[]): string {
	const handles = offers.flatMap((offer) => (offer.host === 'Tangled' ? [offer.owner.handle] : []));
	return `You are signed in to several accounts on Tangled. Say which one owns the repository with --owner <handle>: ${handles.join(', ')}`;
}

/** What there is to choose from on both hosts. Says why one is not among them. */
export async function everyOffer(context: Context): Promise<Offer[]> {
	const offers: Offer[] = [];
	for (const host of ['Tangled', 'GitHub'] as const) {
		try {
			offers.push(...(await offersOn(context, host)));
		} catch (error) {
			console.log(`${host} is not offered: ${(error as Error).message}`);
		}
	}
	return offers;
}

function labelOf(place: Place): string {
	const where = `${place.host}, ${place.visibility}`;
	return place.host === 'Tangled' ? `${where}, as ${place.owner.handle}` : where;
}

/** Asks which of `offers` the repository goes to, and whether others can see it. */
export async function askPlace(
	context: Context,
	offers: Offer[],
	missing: string
): Promise<Place | undefined> {
	if (offers.length === 0) return undefined;
	const places = offers.flatMap((offer): Place[] => [
		{ ...offer, visibility: 'private' },
		{ ...offer, visibility: 'public' }
	]);
	return choose<Place | undefined>(context, {
		message: 'Repository?',
		missing,
		options: [
			...places.map((place) => ({
				value: place,
				label: labelOf(place),
				hint: place.visibility === 'public' ? 'anyone can see it' : undefined
			})),
			{ value: undefined, label: 'None', hint: 'add a remote later' }
		]
	});
}

function complain(what: string, error: unknown, next: string): void {
	console.error(`${paint('yellow', `${what}:`)}\n${(error as Error).message}\n\n${next}`);
}

export async function addOnGitHub(
	projectDir: string,
	name: string,
	visibility: Visibility
): Promise<void> {
	try {
		const url = await whileWorking('Creating the GitHub repository', () =>
			github.createRemote(projectDir, name, visibility)
		);
		sayDone(`Created ${url}`);
	} catch (error) {
		complain(
			'The GitHub repository could not be created',
			error,
			'The project itself is fine; add a remote later.'
		);
	}
}

export function sayLetIn({ letIn }: tangled.NewRepository): void {
	for (const handle of letIn) {
		sayDone(`Added ${handle} as a collaborator, so that you can push with your ssh key`);
	}
}

export function sayNoCi(name: string, trouble: string): void {
	console.error(`${paint('yellow', `No CI runs for ${name} yet:`)} ${trouble}`);
}

/** Pushes the project to its empty repository on Tangled, and lets Suede work there. */
export async function fillOnTangled(
	context: Context,
	projectDir: string,
	made: tangled.NewRepository,
	suede: Overview['suede_on_tangled']
): Promise<void> {
	try {
		await whileWorking('Pushing to Tangled', () => tangled.pushFirst(projectDir, made));
		sayDone(`Created ${made.url}`);
	} catch (error) {
		complain(
			`Created ${made.url}, but the first push failed`,
			error,
			'The project itself is fine. To try again: git push -u origin main'
		);
	}
	sayLetIn(made);
	if (made.ciTrouble !== null) sayNoCi(basename(projectDir), made.ciTrouble);
	const access = tangled.accessPageOf(made.path);
	if (!suede) {
		console.log(
			`Suede has no account on Tangled yet, so Claude cannot work there. With an account for it:\n  suede setup --tangled <handle> --key <path>\nThen add <handle> at ${access}`
		);
		return;
	}
	try {
		await whileWorking('Adding Suede', () => tangled.invite(context, made.path, suede.did));
		sayDone(`Added ${suede.handle} as a collaborator, so that Claude can work there`);
	} catch (error) {
		complain(
			`${suede.handle} could not be added as a collaborator, so Claude cannot work there`,
			error,
			`To let it in yourself, add ${suede.handle} at ${access}`
		);
	}
}
