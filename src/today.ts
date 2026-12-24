import { stripVTControlCharacters } from 'node:util';
import { choose, type Choice } from './ask.ts';
import type { Context } from './context.ts';
import { runDelegate } from './delegate.ts';
import { runMerge } from './finish.ts';
import { runGo } from './go.ts';
import { runIssue } from './issue.ts';
import {
	readOverview,
	readOverviewInSteps,
	titleOf,
	usable,
	type Overview,
	type Project,
	type Task,
	type TaskState
} from './projects.ts';
import { runPublish } from './publish.ts';
import { runPrune } from './remove-work.ts';
import { runStart } from './start.ts';
import { paint, plural } from './style.ts';

const MOST_LINES = 5;
const CLEAR_LINE_ABOVE = '\u001B[1A\u001B[2K';

type Action = () => Promise<void>;

interface Need extends Choice<Action> {
	hint: string;
}

/** What wants a person's attention, the most pressing first. */
const PRESSING: ((task: Task) => boolean)[] = [
	...(['ready to merge', 'Claude stopped', 'checks failing'] satisfies TaskState[]).map(
		(state) => (task: Task) => task.state === state
	),
	(task) => task.state === 'in progress' && !task.made_by_claude
];

function needOf(context: Context, project: Project, task: Task): Need {
	if (task.state === 'ready to merge') {
		return {
			label: `Merge ${titleOf(project, task)}`,
			hint: 'ready',
			value: () => runMerge(context, [project.name, task.name], {})
		};
	}
	return {
		label: `Continue ${titleOf(project, task)}`,
		hint: task.state,
		value: async () => {
			if (task.folder) await runGo(context, [project.name, task.name]);
			else console.log(`Its worktree is not on this Mac. ${task.pr?.url ?? ''}`.trim());
		}
	};
}

function needs(context: Context, overview: Overview): Need[] {
	const everything = usable(overview).flatMap((project) =>
		project.tasks.map((task) => ({ project, task }))
	);
	const found = PRESSING.flatMap((isPressing) =>
		everything
			.filter(({ task }) => isPressing(task))
			.map(({ project, task }) => needOf(context, project, task))
	);
	if (found.length <= MOST_LINES) return found;
	const more = found.length - MOST_LINES + 1;
	return [
		...found.slice(0, MOST_LINES - 1),
		{ label: `${more} more`, hint: 'all your work', value: () => runGo(context, []) }
	];
}

/** The projects with merged work that `suede publish` would put out. */
function publishes(context: Context, overview: Overview): Need[] {
	return usable(overview).flatMap(({ name, unpublished }) => {
		if (!unpublished) return [];
		const { changes, unfinished } = unpublished;
		return {
			label: `Publish ${name}`,
			hint: unfinished ? `${unfinished} is not out yet` : plural(changes, 'merged change'),
			value: () => runPublish(context, [name])
		};
	});
}

function linesOf(context: Context, overview: Overview): string[] {
	const [found, waiting] = [needs(context, overview), publishes(context, overview)];
	const rows = (choices: Need[]) =>
		choices.map(({ label, hint }) => `  ${label}  ${paint('dim', hint)}`);
	return [
		...(found.length > 0 ? ['This needs you:', ...rows(found)] : ['Nothing needs you.']),
		...(waiting.length > 0 ? ['Not out yet:', ...rows(waiting)] : [])
	];
}

function actions(context: Context, overview: Overview): Choice<Action>[] {
	const merged = usable(overview)
		.flatMap(({ tasks }) => tasks)
		.filter(({ state, folder }) => state === 'merged' && folder).length;
	return [
		{ label: 'Start something', value: () => runStart(context, []) },
		{ label: 'Delegate something to Claude', value: () => runDelegate(context, [], {}) },
		{ label: 'Note an issue for later', value: () => runIssue(context, []) },
		...(merged
			? [
					{
						label: 'Prune merged worktrees',
						hint: `${merged} merged`,
						value: () => runPrune(context, [], {})
					}
				]
			: [])
	];
}

function hostsOf(overview: Overview): string {
	const hosts = usable(overview).filter(({ on_github }) => on_github);
	return [...new Set(hosts.map(({ host }) => host))].sort().join(' and ') || 'your projects';
}

/** How many rows the lines take in this terminal, which wraps a long one. */
function rowsOf(lines: string[]): number {
	const width = process.stdout.columns;
	return lines
		.map((line) => Math.max(1, Math.ceil(stripVTControlCharacters(line).length / width)))
		.reduce((sum, rows) => sum + rows, 0);
}

/** Shows what this Mac knows while the hosts are asked, and takes it away again for the full answer. */
async function readWithPreview(context: Context): Promise<Overview> {
	let preview: string[] = [];
	try {
		return await readOverviewInSteps(context, (known) => {
			preview = [...linesOf(context, known), paint('dim', `Asking ${hostsOf(known)}…`)];
			console.log(preview.join('\n'));
		});
	} finally {
		process.stdout.write(CLEAR_LINE_ABOVE.repeat(rowsOf(preview)));
	}
}

/** Plain `suede`: what needs the person, and what they can do next. */
export async function runToday(context: Context): Promise<void> {
	const overview = context.canAsk
		? await readWithPreview(context)
		: await readOverview(context, { askHost: true });
	const found = needs(context, overview);
	if (overview.github) {
		console.log(`${overview.github}, so this is what this Mac knows.`);
	}
	if (!context.canAsk) {
		console.log(linesOf(context, overview).join('\n'));
		return;
	}
	const action = await choose<Action>(context, {
		message: found.length > 0 ? 'This needs you:' : 'Nothing needs you. What next?',
		missing: '',
		options: [...found, ...publishes(context, overview), ...actions(context, overview)]
	});
	await action();
}
