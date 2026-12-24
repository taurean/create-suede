import { existsSync } from 'node:fs';
import type { Flags } from './args.ts';
import { askText, choose } from './ask.ts';
import { bootstrapSteps, type Home } from './bootstrap.ts';
import type { Context } from './context.ts';
import { agreeOnAccess, findKey, giveAccess, type NewPlace } from './key-access.ts';
import { isUsable } from './locked-copy.ts';
import { moveTo } from './move.ts';
import { findMissingTools, REQUIRED_TOOLS } from './preflight.ts';
import { addOnGitHub, askPlace, everyOffer, fillOnTangled, readOffers } from './new-repository.ts';
import { projectDirFor, validateProjectName } from './project-name.ts';
import { readOverview } from './projects.ts';
import { sayDone, tildify, whileWorking, wordmark } from './style.ts';
import * as tangled from './tangled-remote.ts';
import { resolveLatestTag } from './template.ts';
import { defaultVersion, VERSIONING_CHOICES } from './versioning.ts';

export const NEW_USAGE = 'Creates ~/Developer/<name> from the latest suede release.';

const MISSING =
	'suede new asks for a name, a purpose, how versions work and a repository. Run it in your own terminal.';

function validateDestination(name: string): string | undefined {
	const nameError = validateProjectName(name);
	if (nameError) return nameError;
	const projectDir = projectDirFor(name);
	return existsSync(projectDir) ? `${tildify(projectDir)} already exists.` : undefined;
}

/** Sees that the repository can be made and that git can push to it, which may take a yes. Makes nothing. */
async function prepareOnTangled(context: Context, owner: tangled.Login, name: string) {
	const path = `${owner.handle}/${name}`;
	const place: NewPlace = { owner, path, again: `suede new ${name} --owner ${owner.handle}` };
	const key = await findKey(context, place);
	await whileWorking('Asking Tangled whether the name is free', () =>
		tangled.requireFree(context, owner, name)
	);
	await agreeOnAccess(context, place, key);
	return { place, key };
}

/** Lets git in, and returns how the repository hashes. */
async function openToGit(
	context: Context,
	made: tangled.NewRepository,
	{ place, key }: Awaited<ReturnType<typeof prepareOnTangled>>
): Promise<string> {
	try {
		await giveAccess(context, place, key);
		return await whileWorking('Asking Tangled how the repository hashes', () =>
			tangled.objectFormatOfNew(made)
		);
	} catch (error) {
		throw new Error(
			`${(error as Error).message}\n\nNo project was made. To start over, delete the empty repository at:\n  ${tangled.settingsOf(made.path)}\nThen run this again:\n  ${place.again}`,
			{ cause: error }
		);
	}
}

/** Returns the name of the project it made. */
export async function runNew(context: Context, [given]: string[], flags: Flags): Promise<string> {
	const missing = await findMissingTools();
	if (missing.length > 0) {
		const lines = missing.map((tool) => `${tool}: ${REQUIRED_TOOLS[tool]}`);
		throw new Error(`Install these first, then run this again:\n${lines.join('\n')}`);
	}
	const problem = given === undefined ? undefined : validateDestination(given);
	if (problem) throw new Error(problem);
	const named = await readOffers(context, flags);
	if (context.canAsk) console.log(`\n${wordmark()}\n`);
	const offers = named ?? (await everyOffer(context));

	const name =
		given ??
		(await askText(context, {
			message: 'What is it called?',
			placeholder: 'my-project',
			missing: MISSING,
			validate: validateDestination
		}));
	const description = await askText(context, {
		message: 'What is it for, in one line?',
		missing: MISSING
	});
	const versioning = await choose(context, {
		message: 'How should versions work?',
		missing: MISSING,
		options: VERSIONING_CHOICES
	});
	const place = await askPlace(context, offers, MISSING);
	const onTangled =
		place?.host === 'Tangled'
			? { ...place, ...(await prepareOnTangled(context, place.owner, name)) }
			: undefined;

	const projectDir = projectDirFor(name);
	const { tag, commit } = await whileWorking('Finding the latest suede release', () =>
		resolveLatestTag(context.template)
	);
	const made =
		onTangled &&
		(await whileWorking('Creating the repository on Tangled', () =>
			tangled.createRepository(context, onTangled.owner, name, onTangled.visibility)
		));
	const home: Home = {
		host: place?.host === 'GitHub' ? 'github' : 'tangled',
		objectFormat: made && (await openToGit(context, made, onTangled))
	};
	const version = defaultVersion(versioning);
	const fields = { name, version, versioning, description, suedeTag: tag };
	for (const { title, run } of bootstrapSteps(context, projectDir, fields, commit, home)) {
		await whileWorking(title, run).catch((error: Error) => {
			const leftover = existsSync(projectDir)
				? `\n\nWhat was made so far is in ${tildify(projectDir)}.`
				: '';
			const empty = made ? `\n${made.url} is there too, and empty.` : '';
			throw new Error(`${title} failed: ${error.message}${leftover}${empty}`, { cause: error });
		});
	}
	sayDone(`Created ${name} from suede ${tag}`);
	const isListed = isUsable(context);
	const overview = isListed ? await readOverview(context, { project: name }) : undefined;
	if (made) {
		const suede = overview?.suede_on_tangled ?? null;
		await fillOnTangled(context, projectDir, made, suede);
	} else if (place) await addOnGitHub(projectDir, name, place.visibility);

	if (!isListed) {
		console.log(`To have it on your list, run suede setup, then suede add ${tildify(projectDir)}`);
	}
	await moveTo(context, projectDir, {
		arrived: `You're in ${name}`,
		terminal: overview?.terminal ?? 'off'
	});
	return name;
}
