import { choose, type Choice } from './ask.ts';
import type { Context } from './context.ts';
import { issueIn, type Host } from './host.ts';
import { askLocked } from './locked-copy.ts';
import type { Versioning } from './versioning.ts';

/** What the git host calls an issue or a pull request. Only the locked copy may read anything in it. */
type Id = number | string;

export interface Reference {
	id: Id;
	/** How a person reads it, such as `#12`, or `3lzqk22222223` where it is no number. */
	shown: string;
}

interface Issue extends Reference {
	title: string;
}

export type TaskState =
	| 'Claude is on it'
	| 'Claude stopped'
	| 'ready to merge'
	| 'checks failing'
	| 'in progress'
	| 'merged';

/** A piece of work: a worktree, an open pull request, or a worker that runs somewhere else. */
export interface Task {
	/** The name of its worktree, such as `12-recipe-search`; `label` leaves out the number. */
	name: string;
	label: string;
	branch: string | null;
	folder: string | null;
	/** The id of its issue, and how a person reads that. */
	issue: Id | null;
	issue_shown: string | null;
	state: TaskState;
	/** Null when a squash merge is possible and the host could not be asked. */
	merged: boolean | null;
	/** Whether a Claude worker is at work in this very worktree. */
	worker_running: boolean;
	made_by_claude: boolean;
	pr: (Reference & { title: string; url: string }) | null;
}

export interface Project {
	name: string;
	checkout: string;
	/** Whether it is on the person's list; the project someone stands in may not be. */
	listed: boolean;
	problem: string | null;
	base: string;
	has_origin: boolean;
	/** Whether it is on a host, GitHub or Tangled. False once GitHub was asked and `origin` is on neither. */
	on_github: boolean;
	host: Host;
	version: string | null;
	versioning: Versioning | null;
	/** What `suede publish` would put out; null when all is out, or the project names no way to publish. */
	unpublished: {
		/** How many changes merged since the newest release. */
		changes: number;
		/** The newest release, when it was tagged and not published. */
		unfinished: string | null;
	} | null;
	/** Null when the host was not asked or did not answer. */
	issues: Issue[] | null;
	tasks: Task[];
}

/** A project whose folder is gone or is no repository; there is nothing to do in it. */
interface BrokenProject {
	name: string;
	checkout: string;
	listed: boolean;
	problem: string;
	tasks: [];
}

/** What `overview` in `plugin/scripts/suede/overview.py` prints for `suede list --json`. */
export interface Overview {
	projects: (Project | BrokenProject)[];
	/** The project and the worktree that the person stands in. */
	here: { project: string; task: string | null } | null;
	home: string;
	/** Suede's own account on Tangled, once it has one. */
	suede_on_tangled: { handle: string; did: string } | null;
	/** Why a host could not be asked, or null. */
	github: string | null;
	/** Whether `suede` may move the terminal; null while nobody was asked. */
	terminal: 'on' | 'off' | null;
	/** Whether `@home` is backed up. */
	backup: boolean;
	/** Whether Claude's commits are signed as the person's own. */
	signs_commits: boolean;
	/** Whether Claude looks at how each finished task went. */
	session_review: boolean;
}

export async function readOverview(
	context: Context,
	{ project, askHost = false }: { project?: string; askHost?: boolean } = {}
): Promise<Overview> {
	const flags = [...(project === undefined ? [] : ['--project', project])];
	if (!askHost) flags.push('--local');
	return JSON.parse(await askLocked(context, ['list', '--json', ...flags])) as Overview;
}

/** The overview with the hosts' answers. `onKnown` gets what this Mac knows before that. */
export async function readOverviewInSteps(
	context: Context,
	onKnown: (known: Overview) => void
): Promise<Overview> {
	const said = await askLocked(context, ['list', '--json', '--local-first'], (line) =>
		onKnown(JSON.parse(line) as Overview)
	);
	return JSON.parse(said.split('\n')[1] ?? '') as Overview;
}

function works(project: Project | BrokenProject): project is Project {
	return 'base' in project;
}

export function usable({ projects }: Overview): Project[] {
	return projects.filter(works);
}

/** The project of that name, or undefined when there is none. */
export function findProject(overview: Overview, name: string): Project | undefined {
	const project = overview.projects.find((candidate) => candidate.name === name);
	if (project && !works(project)) throw new Error(`${name}: ${project.problem}.`);
	return project;
}

export function requireProject(overview: Overview, name: string): Project {
	const project = findProject(overview, name);
	if (!project) throw new Error(`No project called ${name}. Try suede list.`);
	return project;
}

export function projectHere(overview: Overview): Project | undefined {
	return overview.here ? findProject(overview, overview.here.project) : undefined;
}

/** Why the host did not say what is open in the project, or undefined when it did or was not needed. */
export function unanswered({ name, on_github, issues, problem }: Project): string | undefined {
	return on_github && !issues ? `${name}: ${problem}` : undefined;
}

export function inProgress(project: Project): Task[] {
	return project.tasks.filter(({ state }) => state !== 'merged');
}

/** The project someone stands in first, then the rest by name. */
export function currentFirst(overview: Overview): Project[] {
	const here = projectHere(overview);
	return [...(here ? [here] : []), ...usable(overview).filter((project) => project !== here)];
}

function progressHint(project: Project): string | undefined {
	const count = inProgress(project).length;
	return count ? `${count} in progress` : undefined;
}

/** The projects as a menu shows them, the one that someone stands in first. */
export function projectChoices(overview: Overview): Choice<Project>[] {
	return currentFirst(overview).map((project) => ({
		value: project,
		label: project.name,
		hint: project.name === overview.here?.project ? "you're here" : progressHint(project)
	}));
}

export async function chooseProject(
	context: Context,
	overview: Overview,
	question: { command: string; message: string }
): Promise<Project> {
	const options = projectChoices(overview);
	if (options.length === 0) {
		throw new Error('No projects yet. `suede new` makes one, and `suede add` lists one you have.');
	}
	const names = options.map(({ label }) => label).join(', ');
	return choose(context, {
		message: question.message,
		missing: `suede ${question.command} needs a project: ${names}`,
		options
	});
}

/** The project a command is about: the one named, else the one someone stands in, else their choice. */
export async function pickProject(
	context: Context,
	overview: Overview,
	name: string | undefined,
	question: Parameters<typeof chooseProject>[2]
): Promise<Project> {
	if (name !== undefined) return requireProject(overview, name);
	return projectHere(overview) ?? chooseProject(context, overview, question);
}

/** The task that a person means by its issue, the name of its worktree, or its branch. */
export function findTask({ tasks }: Pick<Project, 'tasks'>, wanted: string): Task | undefined {
	const issue = issueIn(wanted);
	const matches = (task: Task) =>
		issue === undefined
			? [task.name, task.label, task.branch].includes(wanted)
			: isForIssue(task, issue);
	const found = tasks.filter(matches);
	return found.find(({ folder }) => folder !== null) ?? found[0];
}

/** What a person types for an issue that they see as `#12`. */
export function keyOf(shown: string): string {
	return shown.replace(/^#/, '');
}

/** Whether it is the issue of which `issueIn` gave `wanted`. */
export function isIssue({ id, shown }: Reference, wanted: string): boolean {
	return keyOf(shown) === wanted || String(id) === wanted;
}

export function isForIssue(task: Task, wanted: string): boolean {
	const issue = issueOf(task);
	return issue !== undefined && isIssue(issue, wanted);
}

export function issueOf({ issue, issue_shown }: Task): Reference | undefined {
	return issue === null || issue_shown === null ? undefined : { id: issue, shown: issue_shown };
}

export function taskHere(overview: Overview): Task | undefined {
	const name = overview.here?.task;
	return projectHere(overview)?.tasks.find((task) => task.name === name);
}

/** How a task is named to a person. */
export function titleOf(project: Pick<Project, 'name'>, task: Pick<Task, 'label'>): string {
	return `${project.name} · ${task.label}`;
}
