import { askText, askYesOrNo, choose } from './ask.ts';
import type { Context } from './context.ts';
import { issueIn, linkIn, withoutLink } from './host.ts';
import {
	chooseProject,
	findProject,
	findTask,
	inProgress,
	keyOf,
	projectHere,
	readOverview,
	requireProject,
	unanswered,
	type Overview,
	type Project,
	type Task
} from './projects.ts';

/** What someone wants to work on. A title has no issue yet. */
export type Subject = { task: Task } | { issue: string } | { title: string };

interface Target {
	project: Project;
	/** Undefined when it still has to be asked for. */
	subject: Subject | undefined;
	/** Whether anything was asked so far. */
	asked: boolean;
}

async function readSubject(project: Project, given: string): Promise<Subject> {
	const text = await withoutLink(project.checkout, given);
	if (linkIn(text)) throw new Error(`${text} is not in the repository of ${project.name}.`);
	const task = findTask(project, text);
	if (task?.folder) return { task };
	const issue = issueIn(text);
	return issue === undefined ? { title: text } : { issue };
}

/**
 * Reads `[project] [issue or title]`. One argument is a project when it names one, else it is about
 * the project someone stands in; and one unknown word may be a project's name with a typing error,
 * so it becomes an issue only on a yes. Undefined when that answer is no.
 */
export async function readTarget(
	context: Context,
	overview: Overview,
	command: string,
	words: string[],
	question = 'Which project?'
): Promise<Target | undefined> {
	const [first, second] = words;
	if (first === undefined) {
		const project = await chooseProject(context, overview, { command, message: question });
		return { project, subject: undefined, asked: true };
	}
	if (second !== undefined) {
		const project = requireProject(overview, first);
		return { project, subject: await readSubject(project, second), asked: false };
	}
	const named = findProject(overview, first);
	if (named) return { project: named, subject: undefined, asked: false };

	const isOneWord = !/\s/.test(first.trim()) && !issueIn(first) && !linkIn(first);
	const here = projectHere(overview);
	if (!here) {
		if (isOneWord) requireProject(overview, first);
		const project = await chooseProject(context, overview, { command, message: question });
		return { project, subject: await readSubject(project, first), asked: true };
	}
	const subject = await readSubject(here, first);
	if ('title' in subject && isOneWord) {
		const yes = await askYesOrNo(context, {
			message: here.on_github
				? `No project is called ${first}. File an issue called “${first}” in ${here.name}?`
				: `No project is called ${first}. Start a task called “${first}” in ${here.name}?`,
			missing: `No project called ${first}. To file an issue called that: suede ${command} ${here.name} ${first}`
		});
		return yes ? { project: here, subject, asked: true } : undefined;
	}
	return { project: here, subject, asked: false };
}

/**
 * The project again, now with what its host says: its open issues, or that it is on neither host.
 * Stops when the host cannot say.
 */
export async function withHost(
	context: Context,
	project: Project,
	nothing: string
): Promise<Project> {
	if (!project.on_github) return project;
	const overview = await readOverview(context, { project: project.name, askHost: true });
	if (overview.github) throw new Error(`${overview.github}. ${nothing}`);
	const asked = requireProject(overview, project.name);
	const problem = unanswered(asked);
	if (problem) throw new Error(`${problem}. ${nothing}`);
	return asked;
}

export async function askTitle(context: Context, missing: string): Promise<string> {
	return askText(context, { message: 'Title:', missing });
}

/** The menu of a project's open issues, with the way to a new one first. */
export async function chooseIssue(
	context: Context,
	project: Project,
	issues: NonNullable<Project['issues']>,
	command: string
): Promise<Subject> {
	const started = new Set(inProgress(project).map(({ issue }) => issue));
	const missing = `suede ${command} needs an issue of ${project.name}, by number, or a title for a new one`;
	const issue = await choose<(typeof issues)[number] | undefined>(context, {
		message: 'What are you working on?',
		missing,
		options: [
			{ value: undefined, label: 'New issue' },
			...issues.map((value) => ({
				value,
				label: `${value.shown} ${value.title}`,
				hint: started.has(value.id) ? 'in progress' : undefined
			}))
		]
	});
	if (issue === undefined) return { title: await askTitle(context, missing) };
	const task = project.tasks.find((candidate) => candidate.issue === issue.id && candidate.folder);
	return task ? { task } : { issue: keyOf(issue.shown) };
}
