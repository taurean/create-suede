import { choose, type Choice } from './ask.ts';
import type { Context } from './context.ts';
import { withoutLink } from './host.ts';
import { moveTo } from './move.ts';
import {
	currentFirst,
	findProject,
	findTask,
	inProgress,
	projectHere,
	readOverview,
	titleOf,
	usable,
	type Overview,
	type Project,
	type Task
} from './projects.ts';
import { paint } from './style.ts';

const HOME = 'home';
const NO_HARM = 'go never creates anything';

interface Place {
	folder: string;
	arrived: string;
	warning?: string;
	/** The words after `suede go` that lead straight here. */
	words: string;
}

function home(overview: Overview): Place {
	return { folder: overview.home, arrived: "You're in suede home.", words: HOME };
}

function mainCheckout({ name, checkout }: Project): Place {
	return { folder: checkout, arrived: `You're in ${name}`, words: name };
}

function placeOf(project: Project, task: Task & { folder: string }): Place {
	return {
		folder: task.folder,
		arrived: `You're in ${titleOf(project, task)}`,
		warning:
			task.state === 'Claude is on it'
				? `Careful: Claude is working on ${task.label} right now.`
				: undefined,
		words: `${project.name} ${task.label}`
	};
}

function hasFolder(task: Task): task is Task & { folder: string } {
	return task.folder !== null;
}

async function findPlace(project: Project, wanted: string): Promise<Place | undefined> {
	const task = findTask(project, await withoutLink(project.checkout, wanted));
	return task && hasFolder(task) ? placeOf(project, task) : undefined;
}

async function readPlace(
	overview: Overview,
	first: string,
	second: string | undefined
): Promise<Place> {
	if (first === HOME && second === undefined) return home(overview);
	const project = findProject(overview, first);
	if (project && second === undefined) return mainCheckout(project);
	if (project && second !== undefined) {
		const place = await findPlace(project, second);
		if (place) return place;
		throw new Error(
			`${first} has no task called ${second}. ${NO_HARM}. To make it: suede start ${first} ${second}`
		);
	}
	const here = projectHere(overview);
	const inThisProject = here && second === undefined ? await findPlace(here, first) : undefined;
	if (inThisProject) return inThisProject;
	const found =
		second === undefined
			? await Promise.all(usable(overview).map((candidate) => findPlace(candidate, first)))
			: [];
	const elsewhere = found.filter((place) => place !== undefined);
	const [only, ...others] = elsewhere;
	if (only && others.length === 0) return only;
	if (only) {
		const names = elsewhere.map(({ words }) => `suede go ${words}`).join(', ');
		throw new Error(`More than one project has a task ${first}: ${names}`);
	}
	throw new Error(`Nothing called ${first}. ${NO_HARM}, so no harm done.`);
}

async function choosePlace(context: Context, overview: Overview): Promise<Place> {
	const projects = currentFirst(overview);
	const options: Choice<Place>[] = projects.flatMap((project) => [
		{
			value: mainCheckout(project),
			label: project.name,
			hint: project.name === overview.here?.project ? "you're here" : 'project'
		},
		...inProgress(project)
			.filter(hasFolder)
			.map((task) => ({
				value: placeOf(project, task),
				label: titleOf(project, task),
				hint: task.state
			}))
	]);
	options.push({ value: home(overview), label: HOME, hint: 'talk to Claude' });
	const names = [...projects.map(({ name }) => name), HOME].join(', ');
	return choose(context, {
		message: 'Where to?',
		missing: `suede go needs a place: ${names}, or a project and one of its tasks`,
		options
	});
}

export async function runGo(context: Context, words: string[]): Promise<void> {
	const [first, second] = words;
	const overview = await readOverview(context, {
		askHost: first === undefined && context.canAsk
	});
	const place =
		first === undefined
			? await choosePlace(context, overview)
			: await readPlace(overview, first, second);
	if (place.warning) console.log(paint('yellow', place.warning));
	const { folder, arrived, words: shortcut } = place;
	await moveTo(context, folder, { arrived, terminal: overview.terminal });
	if (first === undefined) console.log(paint('dim', `next time: suede go ${shortcut}`));
}
