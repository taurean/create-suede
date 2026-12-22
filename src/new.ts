import { existsSync } from 'node:fs';
import type { Flags } from './args.ts';
import { askText, choose } from './ask.ts';
import { bootstrapSteps, type Home } from './bootstrap.ts';
import type { Context } from './context.ts';
import { isUsable } from './locked-copy.ts';
import { moveTo } from './move.ts';
import { findMissingTools, REQUIRED_TOOLS } from './preflight.ts';
import {
	addOnGitHub,
	askInstead,
	askPlace,
	fillOnTangled,
	readHost,
	type Place
} from './new-repository.ts';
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

/** Makes the repository for the place, if that is on Tangled. Gives the place, which can be another one then. */
async function makeOnTangled(
	context: Context,
	name: string,
	place: Place | undefined
): Promise<{ place?: Place; made?: tangled.NewRepository }> {
	if (place?.host !== 'Tangled') return { place };
	const make = async () => {
		const login = await tangled.signedIn();
		await tangled.requireFree(login, name);
		return tangled.createRepository(login, name, place.visibility);
	};
	try {
		return { place, made: await whileWorking('Creating the repository on Tangled', make) };
	} catch (error) {
		if (error instanceof tangled.PrivateRefused) {
			return { place: await askInstead(context, MISSING) };
		}
		throw error;
	}
}

export async function runNew(context: Context, [given]: string[], flags: Flags): Promise<void> {
	const missing = await findMissingTools();
	if (missing.length > 0) {
		const lines = missing.map((tool) => `${tool}: ${REQUIRED_TOOLS[tool]}`);
		throw new Error(`Install these first, then run this again:\n${lines.join('\n')}`);
	}
	const problem = given === undefined ? undefined : validateDestination(given);
	if (problem) throw new Error(problem);
	const host = await readHost(flags);
	if (context.canAsk) console.log(`\n${wordmark()}\n`);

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
	const wanted = await askPlace(context, host, MISSING);

	const projectDir = projectDirFor(name);
	const { tag, commit } = await whileWorking('Finding the latest suede release', () =>
		resolveLatestTag(context.template)
	);
	const { place, made } = await makeOnTangled(context, name, wanted);
	const home: Home = {
		host: place?.host === 'GitHub' ? 'github' : 'tangled',
		objectFormat: made?.objectFormat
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
	if (made) await fillOnTangled(projectDir, made, overview?.suede_on_tangled ?? null);
	else if (place) await addOnGitHub(projectDir, name, place.visibility);

	if (!isListed) {
		console.log(`To have it on your list, run suede setup, then suede add ${tildify(projectDir)}`);
	}
	await moveTo(context, projectDir, {
		arrived: `You're in ${name}`,
		terminal: overview?.terminal ?? 'off'
	});
}
