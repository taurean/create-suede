import { appendFileSync, existsSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { Exit, type Context } from './context.ts';
import { linkEnvFiles } from './env-files.ts';
import { run } from './exec.ts';
import { NO_REMOTE } from './host.ts';
import { install, installCommand } from './install.ts';
import { fileIssue } from './issue.ts';
import { moveTo } from './move.ts';
import { runGit } from './git-access.ts';
import {
	findTask,
	isIssue,
	issueOf,
	keyOf,
	readOverview,
	requireProject,
	titleOf,
	type Project,
	type Reference
} from './projects.ts';
import { paint, sayDone, tildify, whileWorking } from './style.ts';
import { askTitle, chooseIssue, readTarget, withHost, type Subject } from './target.ts';
import { inTurn } from './turn.ts';

const WORKTREES = '.claude/worktrees';
const LONGEST_SLUG = 40;
/** In a worktree's own git folder while an install runs there, so that a stopped one is noticed. */
const INSTALLING = 'suede-installing';

export interface Work {
	issue: Reference | undefined;
	title: string;
	/** The branch of an open pull request for the issue that has no worktree here. */
	branch?: string;
}

interface Made {
	name: string;
	label: string;
	folder: string;
	isNew: boolean;
	/** The install command that failed, with what it said. */
	failure: { command: string; said: string } | undefined;
	installed: boolean;
	madeByClaude: boolean;
}

/** `Add recipe search!` is `add-recipe-search`; a title without a letter or digit gives nothing. */
export function slugOf(title: string): string {
	const slug = title
		.normalize('NFKD')
		.replace(/[\u0300-\u036F']/g, '')
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, '-')
		.replace(/^-|-$/g, '');
	if (slug.length <= LONGEST_SLUG) return slug;
	const cut = slug.slice(0, LONGEST_SLUG + 1);
	return cut.slice(0, cut.includes('-') ? cut.lastIndexOf('-') : LONGEST_SLUG);
}

function worktreeName({ issue, title }: Work): string {
	const slug = slugOf(title);
	if (issue) return slug ? `${keyOf(issue.shown)}-${slug}` : keyOf(issue.shown);
	// `suede` takes a worktree of one of these names for a reviewer's or a tester's.
	return !slug || /^(?:review|tester)-/.test(slug) ? `task-${slug}`.replace(/-$/, '') : slug;
}

/** `worktrees.py` reads it. Not a git setting, because Suede leaves the project's `.git/config` as it is. */
async function rememberIssue(checkout: string, branch: string, id: Reference['id']): Promise<void> {
	const folder = await gitPath(checkout, 'suede-issues');
	mkdirSync(folder, { recursive: true });
	writeFileSync(join(folder, encodeURIComponent(branch)), String(id));
}

async function gitPath(checkout: string, ...path: string[]): Promise<string> {
	const args = ['rev-parse', '--path-format=absolute', '--git-path', join(...path)];
	return (await run('git', args, checkout)).trimEnd();
}

/** Keeps the worktrees out of `git status` without changing a tracked file. */
async function ignoreWorktrees(checkout: string): Promise<void> {
	const isIgnored = await run('git', ['check-ignore', '--quiet', `${WORKTREES}/x`], checkout).then(
		() => true,
		() => false
	);
	if (isIgnored) return;
	const common = (
		await run('git', ['rev-parse', '--path-format=absolute', '--git-common-dir'], checkout)
	).trimEnd();
	mkdirSync(join(common, 'info'), { recursive: true });
	appendFileSync(join(common, 'info', 'exclude'), `\n${WORKTREES}/\n`);
}

async function exists(checkout: string, ref: string): Promise<boolean> {
	return run('git', ['rev-parse', '--verify', '--quiet', ref], checkout).then(
		() => true,
		() => false
	);
}

/** Where a new branch starts: `branch`, or else the base branch, as origin has it now. */
async function startingPoint(project: Project, branch = project.base): Promise<string> {
	const { checkout, base, has_origin, name } = project;
	if (!has_origin) return (await exists(checkout, `refs/heads/${base}`)) ? base : 'HEAD';
	await runGit('fetch', ['origin', branch], { cwd: checkout }).catch((error: Error) => {
		throw new Error(
			`Could not get ${branch} of ${name} from origin, so nothing was made. ${error.message}`,
			{ cause: error }
		);
	});
	return `origin/${branch}`;
}

export async function addWorktree(project: Project, name: string, work: Work): Promise<string> {
	const { checkout } = project;
	const folder = join(checkout, WORKTREES, name);
	const branch = work.branch ?? `worktree-${name}`;
	await ignoreWorktrees(checkout);
	const from = (await exists(checkout, `refs/heads/${branch}`))
		? [folder, branch]
		: ['--no-track', '-b', branch, folder, await startingPoint(project, work.branch)];
	// Before the worktree, so that one from a run that was stopped is found by its issue.
	if (work.issue) await rememberIssue(checkout, branch, work.issue.id);
	await run('git', ['worktree', 'add', '--quiet', ...from], checkout);
	return folder;
}

async function installMissing(folder: string): Promise<Pick<Made, 'failure' | 'installed'>> {
	const command = installCommand(folder);
	const marker = await gitPath(folder, INSTALLING);
	const isMissing = existsSync(marker) || !existsSync(join(folder, 'node_modules'));
	if (!command || !isMissing) return { failure: undefined, installed: false };
	writeFileSync(marker, '');
	try {
		await whileWorking('Installing dependencies', () => install(command, folder));
	} catch (error) {
		return {
			failure: { command: command.join(' '), said: (error as Error).message },
			installed: false
		};
	}
	rmSync(marker);
	return { failure: undefined, installed: true };
}

/** Makes the worktree for the work, or finds the one it has and adds what is missing there. */
async function makeOrResume(context: Context, project: Project, work: Work): Promise<Made> {
	const wanted = work.issue ? keyOf(work.issue.shown) : worktreeName(work);
	const lock = await gitPath(project.checkout, `suede-start-${wanted}.lock`);
	const onWaiting = () => console.log('Another terminal is starting this. Waiting for it…');
	return inTurn(lock, onWaiting, async () => {
		const now = requireProject(
			await readOverview(context, { project: project.name }),
			project.name
		);
		const task = findTask(now, wanted);
		if (task?.worker_running) {
			throw new Error(
				`Claude is working on ${task.label} right now, so start leaves it alone. To look: suede go ${project.name} ${task.label}`
			);
		}
		const name = task?.name ?? worktreeName(work);
		const folder =
			task?.folder ??
			(await whileWorking('Making the worktree', () => addWorktree(now, name, work)));
		const madeByClaude = task?.made_by_claude ?? false;
		if (!madeByClaude) await linkEnvFiles(now.checkout, folder);
		const label = task?.label ?? (work.issue ? slugOf(work.title) || name : name);
		const isNew = !task?.folder;
		return { name, label, folder, isNew, madeByClaude, ...(await installMissing(folder)) };
	});
}

/** Reads the work from a project that `withHost` gave. */
export async function readWork(
	context: Context,
	project: Project,
	subject: Subject
): Promise<Work | undefined> {
	if ('task' in subject) {
		return { issue: issueOf(subject.task), title: subject.task.name };
	}
	if (!project.on_github) {
		if ('title' in subject) return { issue: undefined, title: subject.title };
		throw new Error(`${project.name} ${NO_REMOTE}, so it has no issues. Give a title.`);
	}
	if ('title' in subject) {
		const issue = await fileIssue(context, project, subject.title);
		return issue && { issue, title: subject.title };
	}
	const wanted = subject.issue;
	const issue = project.issues?.find((each) => isIssue(each, wanted));
	if (!issue) {
		const shown = /^\d+$/.test(wanted) ? `#${wanted}` : wanted;
		throw new Error(`${project.name} has no open issue ${shown}.`);
	}
	const task = project.tasks.find((candidate) => candidate.issue === issue.id && candidate.pr);
	return { issue, title: issue.title, branch: task?.branch ?? undefined };
}

export async function chooseSubject(
	context: Context,
	project: Project,
	command: string
): Promise<Subject> {
	return project.issues
		? chooseIssue(context, project, project.issues, command)
		: { title: await askTitle(context, `suede ${command} needs a title for the task`) };
}

function sayWhatHappened(project: Project, made: Made): void {
	const { label, isNew, installed, failure, madeByClaude, folder } = made;
	if (!isNew) console.log(`${label} already exists, so here it is.`);
	if (isNew) sayDone(`Made the worktree${installed ? ' and installed dependencies' : ''}`);
	else if (installed) sayDone('Installed dependencies');
	if (isNew && !project.on_github) {
		console.log(`${project.name} ${NO_REMOTE}, so there is no issue for it.`);
	}
	if (madeByClaude) console.log('Claude made this worktree, so it has no env files.');
	if (failure) {
		console.error(
			`${paint('red', '✗')} The install failed:\n${failure.said}\n\nThe worktree is there. To try again: cd ${tildify(folder)} && ${failure.command}`
		);
	}
}

export async function runStart(context: Context, words: string[]): Promise<void> {
	const overview = await readOverview(context);
	const target = await readTarget(context, overview, 'start', words);
	if (!target) {
		console.log('Nothing started.');
		return;
	}
	const isUnderWay = target.subject && 'task' in target.subject;
	const project = isUnderWay
		? target.project
		: await withHost(context, target.project, 'Nothing was made.');
	const subject = target.subject ?? (await chooseSubject(context, project, 'start'));
	const work = await readWork(context, project, subject);
	if (!work) {
		console.log('Nothing started.');
		return;
	}
	const made = await makeOrResume(context, project, work);
	sayWhatHappened(project, made);
	await moveTo(context, made.folder, {
		arrived: `You're in ${titleOf(project, made)}`,
		terminal: overview.terminal
	});
	if (target.asked || !target.subject) {
		const again = work.issue ? keyOf(work.issue.shown) : made.label;
		console.log(paint('dim', `next time: suede start ${project.name} ${again}`));
	}
	if (made.failure) throw new Exit(1);
}
