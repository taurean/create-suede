import { spawnSync } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import type { Flags } from './args.ts';
import { askAtLength, Cancelled, choose } from './ask.ts';
import type { Context } from './context.ts';
import { Exit } from './context.ts';
import { issueIn, linkIn } from './host.ts';
import { askLocked, runLocked } from './locked-copy.ts';
import { runNew } from './new.ts';
import { projectDirFor } from './project-name.ts';
import {
	chooseProject,
	findProject,
	findTask,
	isForIssue,
	issueOf,
	keyOf,
	projectChoices,
	projectHere,
	readOverview,
	requireProject,
	type Overview,
	type Project,
	type Task
} from './projects.ts';
import { readWork, type Work } from './start.ts';
import { tildify } from './style.ts';
import { readSubject, withHost, type Subject } from './target.ts';

const GOAL = 'Describe the goal';
const CONTEXT = ['Curveballs to consider', 'Starting shape to consider', 'Additional comments'];
const NO_SESSION = 'No session was started.';
const NO_TEXT = `Where nobody can answer questions, the goal comes from a file or a pipe, and no text came from either. ${NO_SESSION} Pass it with --from <file>, or pipe it in.`;

/** Each question with its answer. Text that came from a file or a pipe answers none. */
type Answers = [question: string | null, answer: string][];

/** Where the goal belongs. No name means more than one project, or not sure. */
interface Place {
	name: string | undefined;
	isNew: boolean;
}

function openTask({ tasks }: Project, subject: Subject): Task | undefined {
	const task =
		'task' in subject
			? subject.task
			: tasks.find((each) => 'issue' in subject && isForIssue(each, subject.issue));
	return task?.state === 'merged' ? undefined : task;
}

function promptFor(project: Project, { issue, title }: Work): string {
	const what = issue ? `issue ${issue.shown}, “${title}”` : `“${title}”`;
	return `In the project ${project.name}, have a worker do ${what}. Plan it with me first if it needs a decision.`;
}

function openClaude(
	home: string,
	project: string | undefined,
	prompt: string,
	keyboard: 'inherit' | number = 'inherit'
): void {
	console.log(`Opened suede home with ${project ?? 'no project'} chosen.`);
	const { status, error } = spawnSync('claude', [prompt], {
		cwd: home,
		stdio: [keyboard, 'inherit', 'inherit']
	});
	if (error) {
		throw new Error(
			`Could not start Claude in ${home}: ${error.message}. If \`claude\` is not installed: curl -fsSL https://claude.ai/install.sh | bash`,
			{ cause: error }
		);
	}
	if (status !== 0) throw new Exit(status ?? 1);
}

async function delegateIssue(
	context: Context,
	overview: Overview,
	chosen: Project,
	given: string
): Promise<void> {
	let subject = await readSubject(chosen, given);
	const project = await withHost(context, chosen, 'Nothing was delegated.');
	const task = openTask(project, subject);
	if (task) {
		throw new Error(
			`${task.label} is already in progress. Try suede go ${project.name} ${task.label}.`
		);
	}
	// What is left of a merged task is no reason not to have its open issue done again.
	const issue = 'task' in subject ? issueOf(subject.task) : undefined;
	if (issue) subject = { issue: keyOf(issue.shown) };
	const work = await readWork(context, project, subject);
	if (!work) {
		console.log('Nothing delegated.');
		return;
	}
	openClaude(overview.home, project.name, promptFor(project, work));
}

async function askPlace(context: Context, overview: Overview): Promise<Place> {
	const place = await choose<Place | 'new'>(context, {
		message: 'Which project?',
		missing: NO_TEXT,
		options: [
			...projectChoices(overview).map(({ value, ...shown }) => ({
				...shown,
				value: { name: value.name, isNew: false }
			})),
			{ label: 'New project…', value: 'new' },
			{ label: 'More than one, or not sure', value: { name: undefined, isNew: false } }
		]
	});
	return place === 'new' ? { name: await runNew(context, [], {}), isNew: true } : place;
}

async function askGoal(context: Context, given: string | undefined): Promise<Answers> {
	const goal = { message: GOAL, missing: NO_TEXT, isRequired: true, initial: given };
	const answers: Answers = [[GOAL, await askAtLength(context, goal)]];
	for (const message of CONTEXT) {
		const answer = await askAtLength(context, { message, missing: NO_TEXT, isRequired: false });
		if (answer.trim()) answers.push([message, answer]);
	}
	return answers;
}

function decoded(bytes: Buffer): string | undefined {
	try {
		const text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
		return text.includes('\0') ? undefined : text;
	} catch {
		return undefined;
	}
}

/** The goal and its context from the file or the pipe; undefined where the person is asked instead. */
async function readText(
	{ readPiped, canAsk }: Context,
	from: string | undefined
): Promise<string | undefined> {
	if (from === undefined && canAsk) return undefined;
	const source = from ?? 'What was piped in';
	const bytes =
		from === undefined
			? await readPiped?.()
			: await readFile(from).catch((error: Error) => {
					throw new Error(`Cannot read ${from}: ${error.message}. ${NO_SESSION}`, { cause: error });
				});
	const text = decoded(bytes ?? Buffer.alloc(0));
	if (text === undefined) throw new Error(`${source} is not text. ${NO_SESSION}`);
	if (text.trim()) return text;
	throw new Error(from === undefined ? NO_TEXT : `${from} is empty. ${NO_SESSION}`);
}

async function handOver(
	context: Context,
	overview: Overview,
	{ name }: Place,
	answers: Answers
): Promise<void> {
	const words = ['--answers', JSON.stringify(answers), ...(name === undefined ? [] : ['--', name])];
	if (!context.hasScreen) {
		const code = runLocked(context, ['delegate', ...words]);
		if (code !== 0) throw new Exit(code);
		return;
	}
	const { prompt, warnings } = JSON.parse(
		await askLocked(context, ['delegate', '--json', ...words])
	) as { prompt: string; warnings: string[] };
	for (const warning of warnings) console.log(warning);
	// The terminal behind stdout has the keys too, and stdin is the pipe that the text came through.
	openClaude(overview.home, name, prompt, context.readPiped ? process.stdout.fd : 'inherit');
}

/** Whether what someone typed is an issue or a task that is there already, and no new goal. */
function isKnown(project: Project | undefined, given: string): boolean {
	return Boolean(issueIn(given) ?? linkIn(given) ?? (project && findTask(project, given)?.folder));
}

export async function runDelegate(context: Context, words: string[], flags: Flags): Promise<void> {
	const [first, second] = words;
	const from = flags.from as string | undefined;
	const overview = await readOverview(context);
	const named =
		first === undefined
			? undefined
			: second === undefined
				? findProject(overview, first)
				: requireProject(overview, first);
	const given = named ? second : first;
	const near = named ?? projectHere(overview);

	if (given !== undefined && isKnown(near, given)) {
		if (from !== undefined) {
			throw new Error(`${given} is there already, so --from has no use. ${NO_SESSION}`);
		}
		const question = { command: 'delegate', message: 'Which project is this for?' };
		const project = near ?? (await chooseProject(context, overview, question));
		await delegateIssue(context, overview, project, given);
		return;
	}

	const text = await readText(context, from);
	if (text !== undefined && given !== undefined) {
		throw new Error(
			named
				? `“${given}” is a goal, and so is the text. ${NO_SESSION} Give one of them.`
				: `No project is called “${given}”, and the text is the goal already. ${NO_SESSION} Try suede list.`
		);
	}
	const place = named
		? { name: named.name, isNew: false }
		: context.canAsk
			? await askPlace(context, overview)
			: { name: undefined, isNew: false };
	const answers: Answers =
		text === undefined
			? await askGoal(context, given).catch((error: Error) => {
					if (!(error instanceof Cancelled && place.isNew && place.name)) throw error;
					const folder = tildify(projectDirFor(place.name));
					throw new Cancelled(
						`Cancelled. ${NO_SESSION} The project ${place.name} is in ${folder}.`
					);
				})
			: [[null, text]];
	await handOver(context, overview, place, answers);
}
