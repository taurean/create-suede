import type { Flags } from './args.ts';
import { askYesOrNo, choose } from './ask.ts';
import { Exit, type Context } from './context.ts';
import { withoutLink } from './host.ts';
import { askLocked, NeedsYes, runLocked } from './locked-copy.ts';
import {
	findProject,
	findTask,
	projectHere,
	readOverview,
	requireProject,
	taskHere,
	titleOf,
	unanswered,
	usable,
	type Overview,
	type Project,
	type Reference,
	type Task
} from './projects.ts';
import { whileWorking } from './style.ts';

const NOT_SUBMITTED = 'Not submitted yet. Try suede pr first.';
const NOTHING_MERGED = 'Nothing was merged.';

interface PullRequest {
	checkout: string;
	id: Reference['id'];
}

function runOrExit(context: Context, args: string[]): void {
	const code = runLocked(context, args);
	if (code !== 0) throw new Exit(code);
}

/** The flags as the locked copy takes them, but for those in `left`. */
function passedOn(flags: Flags, ...left: string[]): string[] {
	return Object.entries(flags)
		.filter(([name]) => !left.includes(name))
		.flatMap(([name, value]) => (value === true ? [`--${name}`] : [`--${name}`, String(value)]));
}

export async function runTest(context: Context, _words: string[], flags: Flags): Promise<void> {
	runOrExit(context, ['test', ...passedOn(flags)]);
}

export async function runPr(context: Context, _words: string[], flags: Flags): Promise<void> {
	runOrExit(context, ['pr', ...passedOn(flags)]);
}

function pullRequestOf(project: Project, task: Task | undefined): PullRequest {
	const problem = unanswered(project);
	if (!task?.pr) throw new Error(problem ? `${problem}. ${NOTHING_MERGED}` : NOT_SUBMITTED);
	return { checkout: project.checkout, id: task.pr.id };
}

async function readPullRequest(
	overview: Overview,
	first: string,
	second?: string
): Promise<PullRequest | Project> {
	const named = findProject(overview, first);
	if (named && second === undefined) return named;
	const project = second === undefined ? projectHere(overview) : requireProject(overview, first);
	const wanted = second ?? first;
	const task = project && findTask(project, await withoutLink(project.checkout, wanted));
	if (!project) throw new Error(`No project called ${first}. Try suede list.`);
	if (!task) throw new Error(`${project.name} has no task called ${wanted}.`);
	return pullRequestOf(project, task);
}

async function choosePullRequest(context: Context, projects: Project[]): Promise<PullRequest> {
	const open = projects
		.flatMap((project) => project.tasks.map((task) => ({ project, task })))
		.filter(({ task }) => task.pr)
		.sort(
			(a, b) =>
				Number(b.task.state === 'ready to merge') - Number(a.task.state === 'ready to merge')
		);
	const problems = projects.map(unanswered).filter((problem) => problem !== undefined);
	if (open.length === 0) {
		throw new Error(
			problems.length ? `${problems.join('\n')}. ${NOTHING_MERGED}` : 'No pull requests are ready.'
		);
	}
	for (const problem of problems) console.log(problem);
	const { project, task } = await choose(context, {
		message: 'Which pull request?',
		missing: `suede merge needs a task: ${open.map(({ project, task }) => `${project.name} ${task.label}`).join(', ')}`,
		options: open.map((value) => ({
			value,
			label: titleOf(value.project, value.task),
			hint: value.task.state
		}))
	});
	return pullRequestOf(project, task);
}

async function findPullRequest(context: Context, [first, second]: string[]): Promise<PullRequest> {
	const overview = await readOverview(context, { askHost: true });
	if (overview.github) throw new Error(`${overview.github}. ${NOTHING_MERGED}`);
	const here = projectHere(overview);
	if (first !== undefined) {
		const found = await readPullRequest(overview, first, second);
		return 'id' in found ? found : choosePullRequest(context, [found]);
	}
	if (here && overview.here?.task) return pullRequestOf(here, taskHere(overview));
	return choosePullRequest(context, here ? [here] : usable(overview));
}

export async function runMerge(context: Context, words: string[], flags: Flags): Promise<void> {
	let args = ['merge', ...passedOn(flags)];
	if (flags.pr === undefined) {
		const { checkout, id } = await findPullRequest(context, words);
		args = [
			'merge',
			...passedOn(flags, 'project', 'repo'),
			...['--repo', checkout, '--pr', String(id)]
		];
	}
	try {
		console.log((await whileWorking('Merging', () => askLocked(context, args))).trimEnd());
	} catch (error) {
		if (!(error instanceof NeedsYes)) throw error;
		const yes = await askYesOrNo(context, {
			message: `${error.message} Merge it?`,
			missing: `${error.message} Nothing was merged. Run this in a terminal to say yes.`
		});
		if (yes) runOrExit(context, [...args, '--without-review']);
		else console.log('Nothing merged.');
	}
}
