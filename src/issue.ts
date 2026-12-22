import { askText, askYesOrNo } from './ask.ts';
import type { Context } from './context.ts';
import { NO_REMOTE } from './host.ts';
import { askLocked, NeedsYes } from './locked-copy.ts';
import {
	projectHere,
	readOverview,
	taskHere,
	titleOf,
	type Project,
	type Reference
} from './projects.ts';
import { sayDone } from './style.ts';
import { readTarget } from './target.ts';

interface FiledIssue extends Reference {
	url: string;
	/** False when an open issue already had the title. */
	filed: boolean;
}

async function file(context: Context, project: Project, title: string, ...flags: string[]) {
	const said = await askLocked(context, ['issue', '--json', ...flags, '--', project.name, title]);
	return JSON.parse(said) as FiledIssue;
}

/** Files the issue and says so. Undefined when the project is someone else's and the answer was no. */
export async function fileIssue(
	context: Context,
	project: Project,
	title: string
): Promise<FiledIssue | undefined> {
	if (!project.on_github) {
		throw new Error(`${project.name} ${NO_REMOTE}, so an issue cannot be filed for it.`);
	}
	const issue = await file(context, project, title).catch(async (error: Error) => {
		if (!(error instanceof NeedsYes)) throw error;
		const yes = await askYesOrNo(context, {
			message: `${error.message} File it?`,
			missing: `${error.message} Nothing was filed. Run this in a terminal to say yes.`
		});
		return yes ? file(context, project, title, '--visible-to-others') : undefined;
	});
	if (issue?.filed) sayDone(`Filed ${project.name} issue ${issue.shown}: ${title}`);
	else if (issue) console.log(`${project.name} issue ${issue.shown} already has that title.`);
	return issue;
}

export async function runIssue(context: Context, words: string[]): Promise<void> {
	const overview = await readOverview(context);
	const target = await readTarget(context, overview, 'issue', words, 'Which project is it for?');
	if (!target) {
		console.log('Nothing filed.');
		return;
	}
	const { project, subject } = target;
	const given = words.at(-1);
	if (subject && 'issue' in subject) {
		throw new Error(`${given} names an issue. suede issue takes a title for a new one.`);
	}
	const title =
		subject && given !== undefined
			? given
			: await askText(context, {
					message: 'What needs doing?',
					missing: `suede issue needs a title: suede issue ${project.name} "Fix the search box"`
				});
	const issue = await fileIssue(context, project, title);
	if (!issue) {
		console.log('Nothing filed.');
		return;
	}
	console.log(issue.url);
	const here = projectHere(overview);
	const task = taskHere(overview);
	if (here && task) console.log(`You're still in ${titleOf(here, task)}.`);
}
