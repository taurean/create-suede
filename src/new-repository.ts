/** Where the repository of a new project goes: on Tangled, on GitHub, or nowhere yet. */
import type { Flags } from './args.ts';
import { choose } from './ask.ts';
import type { Context } from './context.ts';
import { isInstalled } from './exec.ts';
import { HOSTS, type Host, type Visibility } from './host.ts';
import type { Overview } from './projects.ts';
import * as github from './remote.ts';
import { paint, sayDone, whileWorking } from './style.ts';
import * as tangled from './tangled-remote.ts';

export interface Place {
	host: Host;
	visibility: Visibility;
}

const PROGRAMS: Record<Host, { name: string; missing: string }> = {
	Tangled: { name: 'tangled', missing: tangled.NOT_INSTALLED },
	GitHub: { name: 'gh', missing: github.NOT_INSTALLED }
};

async function isReady(host: Host): Promise<boolean> {
	return isInstalled(PROGRAMS[host].name);
}

/** The host of `--host`, whose program has to be here; for Tangled the person's login too. */
export async function readHost({ host }: Flags): Promise<Host | undefined> {
	if (host === undefined) return undefined;
	const named = Object.hasOwn(HOSTS, String(host)) ? HOSTS[String(host)] : undefined;
	if (!named) throw new Error('invalid --host: use tangled or github');
	const why = await obstacle(named);
	if (why !== undefined) throw new Error(why);
	return named;
}

/** Why a repository cannot be made on the host now, or undefined. */
async function obstacle(host: Host): Promise<string | undefined> {
	if (!(await isReady(host))) return PROGRAMS[host].missing;
	return host === 'Tangled'
		? tangled.signedIn().then(
				() => undefined,
				({ message }: Error) => message
			)
		: undefined;
}

/** The hosts to choose from. Says why one is not among them. */
export async function offeredHosts(): Promise<Host[]> {
	const hosts: Host[] = [];
	for (const host of ['Tangled', 'GitHub'] as const) {
		const why = await obstacle(host);
		if (why === undefined) hosts.push(host);
		else console.log(`${host} is not offered: ${why}`);
	}
	return hosts;
}

async function choosePlace(
	context: Context,
	missing: string,
	places: Place[]
): Promise<Place | undefined> {
	return choose<Place | undefined>(context, {
		message: 'Repository?',
		missing,
		options: [
			...places.map((place) => ({
				value: place,
				label: `${place.host}, ${place.visibility}`,
				hint:
					place.visibility === 'public'
						? 'anyone can see it'
						: place.host === 'Tangled'
							? 'not possible yet'
							: undefined
			})),
			{ value: undefined, label: 'None', hint: 'add a remote later' }
		]
	});
}

/** Asks which of `hosts` the repository goes to, and whether others can see it. */
export async function askPlace(
	context: Context,
	hosts: Host[],
	missing: string
): Promise<Place | undefined> {
	if (hosts.length === 0) return undefined;
	const places = hosts.flatMap((host): Place[] => [
		{ host, visibility: 'private' },
		{ host, visibility: 'public' }
	]);
	const place = await choosePlace(context, missing, places);
	if (place?.host === 'Tangled' && place.visibility === 'private') {
		throw new Error(`${tangled.NO_PRIVATE}, so nothing was made.`);
	}
	return place;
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

/** Pushes the project to its empty repository on Tangled, and lets Suede work there. */
export async function fillOnTangled(
	projectDir: string,
	made: tangled.NewRepository,
	login: tangled.Login,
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
	if (!suede) {
		console.log(
			`Suede has no account on Tangled yet, so Claude cannot work there. With an account for it:\n  suede setup --tangled <handle> --key <path>\n  ${tangled.invitation(made.path, '<handle>')}`
		);
		return;
	}
	try {
		await whileWorking('Adding Suede', () => tangled.invite(made.path, suede.did, login));
		sayDone(`Added ${suede.handle} as a collaborator, so that Claude can work there`);
	} catch (error) {
		complain(
			`${suede.handle} could not be added as a collaborator, so Claude cannot work there`,
			error,
			`To try again: ${tangled.invitation(made.path, suede.handle)}`
		);
	}
}
