import type { Flags } from './args.ts';
import { askYesOrNo, choose, chooseMany, requireSomeoneToAsk } from './ask.ts';
import { Exit, type Context } from './context.ts';
import { issueIn, linkIn, NO_REMOTE, withoutLink } from './host.ts';
import { askLocked, runLocked } from './locked-copy.ts';
import {
	chooseProject,
	findProject,
	findTask,
	keyOf,
	projectHere,
	readOverview,
	requireProject,
	taskHere,
	type Overview,
	type Project,
	type Reference
} from './projects.ts';
import { paint, whileWorking } from './style.ts';
import { withHost } from './target.ts';

/** What removing a task's worktree would mean, from `as_data` in `plugin/scripts/suede/removal.py`. */
interface Candidate {
	name: string;
	label: string;
	/** Null when a squash merge is possible and the host could not say. */
	merged: boolean | null;
	/** What would be deleted for good, as one line; empty when nothing would. */
	losses: string;
	/** Why it is not removed now, or null. */
	keep: string | null;
	/** Stands for all of this, so that a yes covers nothing that came later. */
	digest: string;
}

interface Closing extends Reference {
	title: string;
	prs: Reference[];
	worktrees: Candidate[];
	digest: string;
}

const REASONS = ['completed', 'not planned'];

function runOrExit(context: Context, args: string[]): void {
	const code = runLocked(context, args);
	if (code !== 0) throw new Exit(code);
}

function questionAbout({ label, merged, losses }: Candidate): string {
	const deleted = losses
		? `This would be deleted for good: ${losses}.`
		: 'All of it is on origin too.';
	const about = merged ? 'is merged' : 'is not merged';
	const issue = merged ? '' : ' Its issue stays as it is.';
	return `${label} ${about}. ${deleted}${issue} Remove it?`;
}

function hintFor({ merged, losses }: Candidate): string {
	if (!merged) return 'not merged';
	return losses ? 'merged, but holds more' : 'merged';
}

function sayWhatStays(kept: Candidate[], { host }: Project): void {
	for (const { label, merged, keep } of kept) {
		const why = keep ?? `it may be merged, but ${host} could not be asked`;
		if (merged !== false || keep) console.log(paint('dim', `Kept ${label}: ${why}.`));
	}
}

export async function runPrune(context: Context, words: string[], flags: Flags): Promise<void> {
	const overview = await readOverview(context);
	const [name] = words;
	const project =
		name === undefined
			? (projectHere(overview) ??
				(await chooseProject(context, overview, { command: 'prune', message: 'Which project?' })))
			: requireProject(overview, name);
	if (flags.yes || flags['dry-run']) {
		const how = flags['dry-run'] ? '--dry-run' : '--yes';
		runOrExit(context, ['prune', project.name, how]);
		return;
	}
	const missing =
		'suede prune asks which worktrees to remove. Without a terminal, add --dry-run or --yes.';
	requireSomeoneToAsk(context, missing);
	const said = await whileWorking('Looking at the worktrees', () =>
		askLocked(context, ['prune', project.name, '--json'])
	);
	const { worktrees } = JSON.parse(said) as { worktrees: Candidate[] };
	const removable = worktrees.filter(({ merged, keep }) => merged !== null && keep === null);
	sayWhatStays(
		worktrees.filter((candidate) => !removable.includes(candidate)),
		project
	);
	if (removable.length === 0) {
		console.log('Nothing to prune.');
		return;
	}
	const chosen = await chooseMany(context, {
		message: 'Select worktrees to remove:',
		missing,
		options: removable
			.sort((a, b) => Number(b.merged) - Number(a.merged))
			.map((value) => ({ value, label: value.label, hint: hintFor(value) })),
		isTicked: ({ merged }) => merged === true
	});
	const agreed: string[] = [];
	for (const candidate of chosen) {
		const isSafe = candidate.merged && !candidate.losses;
		if (isSafe || (await askYesOrNo(context, { message: questionAbout(candidate), missing }))) {
			agreed.push('--agreed', `${candidate.name}=${candidate.digest}`);
		}
	}
	if (agreed.length === 0) console.log('Nothing removed.');
	else runOrExit(context, ['prune', project.name, ...agreed]);
}

async function chooseIssue(
	context: Context,
	overview: Overview,
	project: Project
): Promise<string> {
	const { name, issues } = await withHost(context, project, 'Nothing closed.');
	if (!issues) throw new Error(`${name} ${NO_REMOTE}, so it has no issues.`);
	const here = project === projectHere(overview) ? taskHere(overview)?.issue : undefined;
	if (issues.length === 0) throw new Error(`${name} has no open issues.`);
	const { id } = await choose(context, {
		message: 'Close which issue?',
		missing: `suede close needs an issue of ${name}: ${issues.map(({ shown }) => keyOf(shown)).join(', ')}`,
		options: issues
			.sort((a, b) => Number(b.id === here) - Number(a.id === here))
			.map((value) => ({
				value,
				label: `${value.shown} ${value.title}`,
				hint: value.id === here ? "you're here" : undefined
			}))
	});
	return String(id);
}

/** The id of an issue, or what was typed for one that no task here was started for. */
async function readIssue(project: Project, given: string): Promise<string> {
	const text = await withoutLink(project.checkout, given);
	// The locked copy refuses a link into another repository.
	const issue = findTask(project, text)?.issue ?? issueIn(text) ?? (linkIn(text) && text);
	if (issue === undefined) {
		throw new Error(`${project.name} has no task called ${text} that has an issue.`);
	}
	return String(issue);
}

/** The issue to close, or undefined for one word that names no project, issue or task. */
async function readClosing(
	context: Context,
	[first, second]: string[]
): Promise<{ project: string; issue: string } | undefined> {
	const overview = await readOverview(context);
	const named = first === undefined ? undefined : findProject(overview, first);
	if (first !== undefined && second !== undefined) {
		const project = requireProject(overview, first);
		return { project: project.name, issue: await readIssue(project, second) };
	}
	const here = named ?? projectHere(overview);
	const isIssue = first !== undefined && Boolean(issueIn(first) ?? linkIn(first));
	if (first !== undefined && !named && !isIssue && !(here && findTask(here, first))) {
		return undefined;
	}
	const project =
		here ??
		(await chooseProject(context, overview, { command: 'close', message: 'Which project?' }));
	const issue =
		first === undefined || named
			? await chooseIssue(context, overview, project)
			: await readIssue(project, first);
	return { project: project.name, issue };
}

async function chooseReason(context: Context, flags: Flags): Promise<string> {
	if (typeof flags.reason === 'string') return flags.reason;
	if (flags.yes || !context.canAsk) return 'completed';
	return choose(context, {
		message: 'Close it as?',
		missing: '',
		options: [
			{ value: 'completed', label: 'Completed' },
			{ value: 'not planned', label: 'Not planned', hint: "won't be done" }
		]
	});
}

function closingQuestion({ shown, title, prs, worktrees }: Closing): string {
	const going = worktrees.filter(({ keep }) => keep === null);
	const parts = [];
	if (going.some(({ merged }) => !merged)) {
		parts.push('Its worktree has unmerged work, which will be deleted');
	} else if (going.length > 0) {
		parts.push('Its worktree will be removed');
	}
	if (prs.length > 0)
		parts.push(parts.length ? 'its pull request closed' : 'Its pull request will be closed');
	return `Close ${shown} ${title}?${parts.length ? ` ${parts.join(', and ')}.` : ''}`;
}

export async function runClose(context: Context, words: string[], flags: Flags): Promise<void> {
	if (typeof flags.reason === 'string' && !REASONS.includes(flags.reason)) {
		throw new Error('invalid --reason: use completed or "not planned"');
	}
	const closing = context.inClaudeSession ? undefined : await readClosing(context, words);
	if (closing === undefined) {
		// The locked copy knows the ids of the workers' tasks, and refuses Claude anything else.
		runOrExit(context, ['close', ...words]);
		return;
	}
	const { project, issue } = closing;
	const reason = await chooseReason(context, flags);
	const args = ['close', project, issue, '--reason', reason];
	if (flags.yes) {
		runOrExit(context, [...args, '--yes']);
		return;
	}
	const missing = 'suede close asks before it closes anything. Without a terminal, add --yes.';
	requireSomeoneToAsk(context, missing);
	const plan = JSON.parse(
		await whileWorking('Looking at the issue', () => askLocked(context, [...args, '--json']))
	) as Closing;
	for (const { label, losses, keep } of plan.worktrees) {
		if (keep) console.log(`The ${label} worktree stays: ${keep}.`);
		else if (losses) console.log(`Deleted for good with ${label}: ${losses}.`);
	}
	if (await askYesOrNo(context, { message: closingQuestion(plan), missing })) {
		runOrExit(context, [...args, '--agreed', plan.digest]);
	} else {
		console.log('Nothing closed.');
	}
}
