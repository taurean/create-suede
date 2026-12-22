import { join, resolve } from 'node:path';
import { askYesOrNo } from './ask.ts';
import type { Context } from './context.ts';
import { askLocked } from './locked-copy.ts';
import type { Project } from './projects.ts';
import { addWorktree } from './start.ts';
import { sayDone, whileWorking } from './style.ts';

const FILES_TASK = 'add-suede';

interface Added {
	project: Project;
	is_new: boolean;
	takes_files: boolean;
	/** Why Suede cannot work on it, with what clears that. */
	trouble: string | null;
}

/** Puts the project in `folder` on the list and says how its versions work. */
export async function register(context: Context, folder: string): Promise<Added> {
	const added = JSON.parse(await askLocked(context, ['add', '--', folder])) as Added;
	const { name, version, versioning } = added.project;
	if (added.is_new) sayDone('Added it to your list');
	else console.log(`${name} is already on your list.`);
	if (version && versioning) console.log(`Its version is ${version}, so it uses ${versioning}.`);
	else console.log(`It has no version to tell a scheme by. To say: suede config versions ${name}`);
	return added;
}

async function addFiles(context: Context, project: Project): Promise<void> {
	const folder = await whileWorking('Making a branch', () =>
		addWorktree(project, FILES_TASK, { issue: undefined, title: FILES_TASK })
	);
	const said = await askLocked(context, ['init', '--keep-existing', '--', folder]);
	const kept = said.split('\n').filter((line) => line.startsWith('kept existing'));
	sayDone(`Added Suede's files to ${project.name} on the branch worktree-${FILES_TASK}`);
	for (const line of kept) console.log(line.replace(join(project.checkout, '/'), ''));
	console.log(
		`Next: suede go ${project.name} ${FILES_TASK}, fill in suede.json, commit, and run suede pr.`
	);
}

export async function runAdd(context: Context, [folder = '.']: string[]): Promise<void> {
	const { project, takes_files, trouble } = await register(context, resolve(context.cwd, folder));
	if (trouble) console.log(trouble);
	if (!takes_files || !context.canAsk) return;
	if (project.tasks.some(({ name }) => name === FILES_TASK)) return;
	const yes = await askYesOrNo(context, {
		message: `Add Suede's checks, git hooks and pull request template to ${project.name}, on a new branch?`,
		missing: ''
	});
	if (yes) await addFiles(context, project);
}
