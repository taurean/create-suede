import { spawnSync } from 'node:child_process';
import type { Context } from './context.ts';
import { Exit } from './context.ts';
import {
	isForIssue,
	issueOf,
	numberIn,
	readOverview,
	type Project,
	type Task
} from './projects.ts';
import { chooseSubject, readWork, type Work } from './start.ts';
import { readTarget, withGitHub, type Subject } from './target.ts';

function openTask({ tasks }: Project, subject: Subject): Task | undefined {
	const task =
		'task' in subject
			? subject.task
			: tasks.find((each) => 'issueNumber' in subject && isForIssue(each, subject.issueNumber));
	return task?.state === 'merged' ? undefined : task;
}

function promptFor(project: Project, { issue, title }: Work): string {
	const what = issue ? `issue ${issue.shown}, “${title}”` : `“${title}”`;
	return `In the project ${project.name}, have a worker do ${what}. Plan it with me first if it needs a decision.`;
}

export async function runDelegate(context: Context, words: string[]): Promise<void> {
	const overview = await readOverview(context);
	const target = await readTarget(
		context,
		overview,
		'delegate',
		words,
		'Which project is this for?'
	);
	if (!target) {
		console.log('Nothing delegated.');
		return;
	}
	const project = await withGitHub(context, target.project, 'Nothing was delegated.');
	let subject = target.subject ?? (await chooseSubject(context, project, 'delegate'));
	const task = openTask(project, subject);
	if (task) {
		throw new Error(
			`${task.label} is already in progress. Try suede go ${project.name} ${task.label}.`
		);
	}
	// What is left of a merged task is no reason not to have its open issue done again.
	const issue = 'task' in subject ? issueOf(subject.task) : undefined;
	if (issue) subject = { issueNumber: numberIn(issue.shown) };
	const work = await readWork(context, project, subject);
	if (!work) {
		console.log('Nothing delegated.');
		return;
	}
	console.log(`Opened suede home with ${project.name} chosen.`);
	const { status, error } = spawnSync('claude', [promptFor(project, work)], {
		cwd: overview.home,
		stdio: 'inherit'
	});
	if (error) {
		throw new Error(
			`Could not start Claude in ${overview.home}: ${error.message}. If \`claude\` is not installed: curl -fsSL https://claude.ai/install.sh | bash`,
			{ cause: error }
		);
	}
	if (status !== 0) throw new Exit(status ?? 1);
}
