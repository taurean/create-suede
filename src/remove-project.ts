import { choose } from './ask.ts';
import { Exit, type Context } from './context.ts';
import { runLocked } from './locked-copy.ts';
import { readOverview } from './projects.ts';

async function chooseListed(context: Context): Promise<string> {
	const { projects, here } = await readOverview(context);
	const listed = projects.filter((project) => project.listed);
	if (listed.length === 0) throw new Error('There is no project on your list.');
	return choose(context, {
		message: 'Remove which project from your list?',
		missing: `suede remove needs a project: ${listed.map(({ name }) => name).join(', ')}`,
		options: listed.map(({ name, problem }) => ({
			value: name,
			label: name,
			hint: name === here?.project ? "you're here" : (problem ?? undefined)
		}))
	});
}

export async function runRemove(context: Context, [given]: string[]): Promise<void> {
	const code = runLocked(context, ['remove', '--', given ?? (await chooseListed(context))]);
	if (code !== 0) throw new Exit(code);
}
