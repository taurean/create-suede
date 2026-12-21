import { Exit, type Context } from './context.ts';
import { runLocked } from './locked-copy.ts';
import { pickProject, readOverview } from './projects.ts';

export async function runNotes(context: Context, [name]: string[]): Promise<void> {
	const project = await pickProject(context, await readOverview(context), name, {
		command: 'notes',
		message: 'Notes for which project?'
	});
	const code = runLocked(context, ['notes', project.name]);
	if (code !== 0) throw new Exit(code);
}
