import { existsSync, mkdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { register } from './add.ts';
import { askText, choose } from './ask.ts';
import type { Context } from './context.ts';
import { run } from './exec.ts';
import { readOverview } from './projects.ts';
import { sayDone, tildify, whileWorking } from './style.ts';

const MISSING = 'suede clone needs a repository: a URL, or <owner>/<name> on GitHub';

interface Repository {
	name: string;
	nameWithOwner: string;
}

async function chooseRepository(context: Context, listed: Set<string>): Promise<string> {
	const yours = context.canAsk
		? (JSON.parse(
				await whileWorking('Asking GitHub for your repositories', () =>
					run('gh', ['repo', 'list', '--limit', '200', '--json', 'name,nameWithOwner'])
				)
			) as Repository[])
		: [];
	const chosen = await choose<string | undefined>(context, {
		message: 'Clone which repository?',
		missing: MISSING,
		options: [
			{ value: undefined, label: 'Paste a URL' },
			...yours
				.filter(({ name }) => !listed.has(name))
				.map(({ name, nameWithOwner }) => ({
					value: nameWithOwner,
					label: name,
					hint: 'yours, on GitHub'
				}))
		]
	});
	return chosen ?? askText(context, { message: 'URL:', missing: MISSING });
}

/** `tide-clock` for `https://github.com/someone/tide-clock.git` and for `someone/tide-clock`. */
function nameOf(repository: string): string {
	const name = /([\w.-]+?)(?:\.git)?\/*$/.exec(repository)?.[1];
	if (!name || repository.startsWith('-') || /^\.+$/.test(name)) {
		throw new Error(`${repository} is not the address of a repository. ${MISSING}.`);
	}
	return name;
}

export async function runClone(context: Context, [given]: string[]): Promise<void> {
	const { projects } = await readOverview(context);
	const listed = new Set(projects.filter((project) => project.listed).map(({ name }) => name));
	const repository = given ?? (await chooseRepository(context, listed));
	const name = nameOf(repository);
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
	await whileWorking(`Cloning ${name}`, () => run('gh', ['repo', 'clone', repository, folder]));
	sayDone(`Cloned ${name} into ${tildify(folder)}`);
	const { project } = await register(context, folder);
	console.log(`Go there: suede go ${project.name}`);
}
