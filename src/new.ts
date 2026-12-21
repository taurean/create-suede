import { existsSync } from 'node:fs';
import { askText, choose } from './ask.ts';
import { bootstrapSteps } from './bootstrap.ts';
import type { Context } from './context.ts';
import { isInstalled } from './exec.ts';
import { isUsable } from './locked-copy.ts';
import { moveTo } from './move.ts';
import { findMissingTools, REQUIRED_TOOLS } from './preflight.ts';
import { projectDirFor, validateProjectName } from './project-name.ts';
import { readOverview } from './projects.ts';
import { createRemote, type Visibility } from './remote.ts';
import { paint, sayDone, tildify, whileWorking, wordmark } from './style.ts';
import { resolveLatestTag } from './template.ts';
import { defaultVersion, VERSIONING_CHOICES } from './versioning.ts';

export const NEW_USAGE = 'Creates ~/Developer/<name> from the latest suede release.';

const MISSING =
	'suede new asks for a name, a purpose, how versions work and a GitHub repository. Run it in your own terminal.';

type RemoteChoice = Visibility | 'none';

function validateDestination(name: string): string | undefined {
	const nameError = validateProjectName(name);
	if (nameError) return nameError;
	const projectDir = projectDirFor(name);
	return existsSync(projectDir) ? `${tildify(projectDir)} already exists.` : undefined;
}

async function askRemote(context: Context): Promise<RemoteChoice> {
	if (!(await isInstalled('gh'))) {
		console.log('gh is not installed, so no GitHub repository will be created.');
		return 'none';
	}
	return choose<RemoteChoice>(context, {
		message: 'GitHub repository?',
		missing: MISSING,
		options: [
			{ value: 'private', label: 'Private' },
			{ value: 'public', label: 'Public', hint: 'anyone can see it' },
			{ value: 'none', label: 'None', hint: 'add a remote later' }
		]
	});
}

export async function runNew(context: Context, [given]: string[]): Promise<void> {
	const missing = await findMissingTools();
	if (missing.length > 0) {
		const lines = missing.map((tool) => `${tool}: ${REQUIRED_TOOLS[tool]}`);
		throw new Error(`Install these first, then run this again:\n${lines.join('\n')}`);
	}
	const problem = given === undefined ? undefined : validateDestination(given);
	if (problem) throw new Error(problem);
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
	const remote = await askRemote(context);

	const projectDir = projectDirFor(name);
	const { tag, commit } = await whileWorking('Finding the latest suede release', () =>
		resolveLatestTag(context.template)
	);
	const version = defaultVersion(versioning);
	const fields = { name, version, versioning, description, suedeTag: tag };
	for (const { title, run } of bootstrapSteps(context, projectDir, fields, commit)) {
		await whileWorking(title, run).catch((error: Error) => {
			const leftover = existsSync(projectDir)
				? `\n\nWhat was made so far is in ${tildify(projectDir)}.`
				: '';
			throw new Error(`${title} failed: ${error.message}${leftover}`, { cause: error });
		});
	}
	sayDone(`Created ${name} from suede ${tag}`);
	if (remote !== 'none') await addRemote(projectDir, name, remote);

	const isListed = isUsable(context);
	if (!isListed) {
		console.log(`To have it on your list, run suede setup, then suede add ${tildify(projectDir)}`);
	}
	await moveTo(context, projectDir, {
		arrived: `You're in ${name}`,
		terminal: isListed ? (await readOverview(context, { project: name })).terminal : 'off'
	});
}

async function addRemote(projectDir: string, name: string, visibility: Visibility): Promise<void> {
	try {
		const url = await whileWorking('Creating the GitHub repository', () =>
			createRemote(projectDir, name, visibility)
		);
		sayDone(`Created ${url}`);
	} catch (error) {
		const { message } = error as Error;
		console.error(
			`${paint('yellow', 'The GitHub repository could not be created:')}\n${message}\n\nThe project itself is fine; add a remote later.`
		);
	}
}
