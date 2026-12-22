import { existsSync } from 'node:fs';
import type { Flags } from './args.ts';
import { askText, choose } from './ask.ts';
import { bootstrapSteps, type Home } from './bootstrap.ts';
import type { Context } from './context.ts';
import type { Visibility } from './host.ts';
import { isUsable } from './locked-copy.ts';
import { moveTo } from './move.ts';
import { findMissingTools, REQUIRED_TOOLS } from './preflight.ts';
import { addOnGitHub, askPlace, fillOnTangled, offeredHosts, readHost } from './new-repository.ts';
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

async function makeOnTangled(context: Context, name: string, visibility: Visibility) {
	const [login] = await tangled.logins(context);
	await tangled.requireFree(login, name);
	return tangled.createRepository(context, login, name, visibility);
}

export async function runNew(context: Context, [given]: string[], flags: Flags): Promise<void> {
	const missing = await findMissingTools();
	if (missing.length > 0) {
		const lines = missing.map((tool) => `${tool}: ${REQUIRED_TOOLS[tool]}`);
		throw new Error(`Install these first, then run this again:\n${lines.join('\n')}`);
	}
	const problem = given === undefined ? undefined : validateDestination(given);
	if (problem) throw new Error(problem);
	const host = await readHost(context, flags);
	if (context.canAsk) console.log(`\n${wordmark()}\n`);
	const hosts = host ? [host] : await offeredHosts(context);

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
	const place = await askPlace(context, hosts, MISSING);

	const projectDir = projectDirFor(name);
	const { tag, commit } = await whileWorking('Finding the latest suede release', () =>
		resolveLatestTag(context.template)
	);
	const made =
		place?.host === 'Tangled'
			? await whileWorking('Creating the repository on Tangled', () =>
					makeOnTangled(context, name, place.visibility)
				)
			: undefined;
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
}
