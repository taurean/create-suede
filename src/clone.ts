import { existsSync, mkdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { register } from './add.ts';
import { askText, choose } from './ask.ts';
import type { Context } from './context.ts';
import { isInstalled } from './exec.ts';
import { clone, nameOf } from './host.ts';
import { readOverview } from './projects.ts';
import { listRepositories } from './remote.ts';
import { sayDone, tildify, whileWorking } from './style.ts';

const MISSING = 'suede clone needs a repository: its URL on Tangled or GitHub, or <owner>/<name>';

async function chooseRepository(context: Context, listed: Set<string>): Promise<string> {
	const yours =
		context.canAsk && (await isInstalled('gh'))
			? await whileWorking('Asking GitHub for your repositories', listRepositories)
			: [];
	const chosen = await choose<string | undefined>(context, {
		message: 'Clone which repository?',
		missing: MISSING,
		options: [
			{ value: undefined, label: 'Paste a URL' },
			...yours
				.filter(({ name }) => !listed.has(name))
				.map(({ name, address }) => ({
					value: address,
					label: name,
					hint: 'yours, on GitHub'
				}))
		]
	});
	return chosen ?? askText(context, { message: 'URL:', missing: MISSING });
}

export async function runClone(context: Context, [given]: string[]): Promise<void> {
	const { projects } = await readOverview(context);
	const listed = new Set(projects.filter((project) => project.listed).map(({ name }) => name));
	const repository = given ?? (await chooseRepository(context, listed));
	const name = nameOf(repository);
	if (name === undefined) {
		throw new Error(`${repository} is not the address of a repository. ${MISSING}.`);
	}
	if (listed.has(name)) {
		throw new Error(`${name} is already on your list. Try suede go ${name}.`);
	}
	const folder = join(homedir(), 'Developer', name);
	if (existsSync(folder)) {
		throw new Error(
			`${tildify(folder)} already exists, so nothing was cloned. If it is this project: suede add ${tildify(folder)}`
		);
	}
	mkdirSync(join(homedir(), 'Developer'), { recursive: true });
	await whileWorking(`Cloning ${name}`, () => clone(repository, folder));
	sayDone(`Cloned ${name} into ${tildify(folder)}`);
	const { project, trouble } = await register(context, folder);
	if (trouble) console.log(trouble);
	console.log(`Go there: suede go ${project.name}`);
}
