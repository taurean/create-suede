/**
 * `suede move`: takes a project from GitHub to Tangled, and back. It keeps no record of a move.
 * The remotes say how far one got: until the end the repository on Tangled is the remote `tangled`,
 * and `origin` is still GitHub.
 */
import { setTimeout as sleep } from 'node:timers/promises';
import type { Flags } from './args.ts';
import { askYesOrNo, Cancelled } from './ask.ts';
import type { Context } from './context.ts';
import { run } from './exec.ts';
import { RemoteFailure, runGit } from './git-access.ts';
import { agreeOnAccess, giveAccess } from './key-access.ts';
import { askLocked } from './locked-copy.ts';
import { filesChangedBy, isSetup, land, makeSetup, requireNoEditSince } from './move-setup.ts';
import {
	findTarget,
	requireRoomFor,
	requireSameHashes,
	tagsOf,
	type Target
} from './move-target.ts';
import { sayNoCi } from './new-repository.ts';
import { pickProject, readOverview, type Overview, type Project } from './projects.ts';
import { openOn, pageOf, type Open } from './remote.ts';
import { paint, plural, sayDone, tildify, whileWorking } from './style.ts';
import * as tangled from './tangled-remote.ts';

const GITHUB = 'github';
const TANGLED = 'tangled';
/** How many issues or pull requests are named before a link stands for the rest. */
const SHOWN = 25;
/** For the project's own `pre-push` hook, which keeps everybody from pushing its base branch. */
const MAY_PUSH_BASE = { SUEDE_ALLOW_PROTECTED_PUSH: '1' };

/** In seconds. The tests make them shorter. */
export const LIMITS = {
	/** For a run to start after the push. */
	start: 60,
	/** For it to end. */
	end: 300,
	between: 5
};

type Suede = NonNullable<Overview['suede_on_tangled']>;

async function git(cwd: string, ...args: string[]): Promise<string> {
	return (await run('git', args, cwd)).trim();
}

/** The address of each remote, by its name. */
async function remotesOf(checkout: string): Promise<Map<string, string>> {
	const said = await git(checkout, 'config', '--get-regexp', '^remote\\..*\\.url$').catch(() => '');
	const found = said.matchAll(/^remote\.(.*)\.url (.*)$/gm);
	return new Map([...found].map(([, name, url]) => [name as string, url as string]));
}

function isOnTangled(address: string | undefined): address is string {
	return address !== undefined && tangled.isUrl(address);
}

function chooseSpindle(path: string): string {
	return `Choose one under Settings → Pipelines: ${tangled.settingsOf(path)}`;
}

function requireNoWorker({ name, tasks }: Project): void {
	const working = tasks.filter(({ worker_running }) => worker_running).map(({ label }) => label);
	if (working.length > 0) {
		throw new Error(
			`Claude is working on ${working.join(', ')} in ${name}. Nothing was changed. Run this again once it is done.`
		);
	}
}

async function requireOnBase({ name, checkout, base }: Project): Promise<void> {
	const branch = await git(checkout, 'branch', '--show-current');
	if (branch === base) return;
	throw new Error(
		`${name} has ${branch || 'no branch'} checked out, and only ${base} moves. Nothing was changed. First:\n  git -C ${tildify(checkout)} switch ${base}`
	);
}

async function requireUpToDate({ name, checkout, base }: Project): Promise<void> {
	await runGit('fetch', ['origin', base], { cwd: checkout });
	const behind = Number(await git(checkout, 'rev-list', '--count', `HEAD..origin/${base}`));
	if (behind === 0) return;
	throw new Error(
		`${name} is ${plural(behind, 'commit')} behind GitHub. Nothing was changed. First:\n  git -C ${tildify(checkout)} pull --ff-only`
	);
}

interface OnGitHub {
	/** Its page, or undefined when GitHub does not say. */
	page?: string;
	/** Why the project counts as private; undefined for a public one. */
	whyPrivate?: string;
}

async function askGitHub({ name, checkout }: Project): Promise<OnGitHub> {
	return pageOf(checkout).then(
		({ url, isPublic }) => ({
			page: url,
			whyPrivate: isPublic ? undefined : `${name} is private on GitHub`
		}),
		({ message }: Error) => ({
			whyPrivate: `it is not known whether ${name} is public on GitHub, so it counts as private (${message})`
		})
	);
}

/** Why Suede cannot read and push there, with what clears it, or undefined when git let it. */
async function troubleAt(
	context: Context,
	{ checkout }: Project,
	address: string
): Promise<string | undefined> {
	const how = ['--from', checkout, '--json', '--', address];
	const { trouble, checked } = JSON.parse(await askLocked(context, ['reach', ...how])) as {
		trouble: string | null;
		checked: boolean;
	};
	if (trouble !== null && !checked) throw new Error(trouble);
	return trouble ?? undefined;
}

function listOpen(kind: string, open: Open[], page: string): string[] {
	const shown = open.slice(0, SHOWN).map(({ number, title, url }) => {
		return `    #${number} ${title}  ${paint('dim', url)}`;
	});
	const rest = open.length - shown.length;
	return [
		`  ${plural(open.length, kind)}`,
		...shown,
		...(rest > 0 ? [`    and ${rest} more: ${page}`] : [])
	];
}

async function describeOpen({ project, page }: Plan): Promise<string[]> {
	if (page === undefined) return ['What is open there is not known, and is not copied.'];
	const { pullRequests, issues } = await openOn(project.checkout);
	if (pullRequests.length + issues.length === 0) return ['No issue or pull request is open there.'];
	return [
		'These stay on GitHub, and are not copied:',
		...(pullRequests.length > 0
			? listOpen('open pull request', pullRequests, `${page}/pulls`)
			: []),
		...(issues.length > 0 ? listOpen('open issue', issues, `${page}/issues`) : [])
	];
}

interface Plan extends OnGitHub {
	project: Project;
	target: Target;
	suede: Suede;
	/** What becomes the base branch on Tangled: the project's own last commit, or one of Suede's on top. */
	commit: string;
	/** The tags that Tangled does not have yet. */
	tags: string[];
	/** Whether Suede has yet to be let in, which the person's login can do. */
	invites: boolean;
}

async function describePush({ project, target, commit, tags }: Plan): Promise<string[]> {
	const { checkout, base } = project;
	const there = target.refs.get(`refs/heads/${base}`);
	const files = await filesChangedBy(checkout, commit);
	const range = there ? [`${there}..HEAD`] : ['HEAD'];
	const own = Number(await git(checkout, 'rev-list', '--count', ...range));
	const main = [
		...(own > 0 ? [plural(own, 'commit')] : []),
		...(files.length > 0 && there !== commit ? ["one on top with Suede's setup files"] : [])
	];
	const pushed = [
		...(main.length > 0 ? [`${base}, ${main.join(' and ')}`] : []),
		...(tags.length > 0 ? [plural(tags.length, 'tag')] : [])
	];
	return [
		`  Push      ${pushed.join(', and ') || 'nothing, it is all there'}`,
		...(main.length > 0 ? files.map((file) => `              ${file}`) : [])
	];
}

async function describe(plan: Plan): Promise<string> {
	const { project, target, suede, page, whyPrivate, invites } = plan;
	const key = target.access?.key;
	const state = target.isNew
		? 'and new'
		: target.refs.size === 0
			? 'there already and empty'
			: 'there already';
	return [
		'',
		paint('bold', `Move ${project.name} from GitHub to Tangled`),
		`  From      ${page ?? `GitHub, but ${whyPrivate}`}`,
		`  To        ${target.url}  ${target.visibility}, ${state}`,
		...(await describePush(plan)),
		`  Suede     ${suede.handle} ${invites ? 'becomes a collaborator' : 'may push there already'}`,
		...(key?.state === 'another'
			? [
					`  You       ${key.account.handle}, which has your ssh key, becomes one too if you say yes to that`
				]
			: []),
		...(target.hasSpindle
			? []
			: [`  CI        none, because there is no spindle. ${chooseSpindle(target.path)}`]),
		'',
		...(await describeOpen(plan)),
		'',
		`The repository on GitHub stays as it is. To go back: suede move ${project.name} --back`,
		''
	].join('\n');
}

/** Stops unless the person's own key lets them push, which git tells without a push. */
async function requireMayPush({ project, target, commit }: Plan): Promise<void> {
	if (target.isNew) return;
	const ref = `${commit}:refs/heads/${project.base}`;
	await runGit('push', ['--dry-run', '--no-verify', target.address, ref], {
		cwd: project.checkout,
		remote: target.address
	}).catch((error: Error) => {
		if (error instanceof RemoteFailure && error.reason === 'login refused') {
			throw new Error(
				`You may not push to ${target.path} with your own ssh key. Nothing was pushed. Its owner lets you in at ${tangled.settingsOf(target.path)}, under Settings → Access.\n${error.message}`,
				{ cause: error }
			);
		}
		throw error;
	});
}

async function makePlan(
	context: Context,
	project: Project,
	suede: Suede,
	wanted: string | undefined
): Promise<Plan> {
	const { checkout, base } = project;
	requireNoWorker(project);
	await requireOnBase(project);
	await whileWorking('Asking GitHub what is new', () => requireUpToDate(project));
	const known = await whileWorking('Asking GitHub about the project', () => askGitHub(project));
	const target = await findTarget(context, project, wanted, known.whyPrivate);
	return whileWorking(`Asking Tangled about ${target.path}`, async () => {
		const there = target.refs.get(`refs/heads/${base}`);
		const isStarted = there !== undefined && (await isSetup(checkout, there));
		if (isStarted) await requireNoEditSince(checkout, there);
		const commit = isStarted ? there : await makeSetup(context, project);
		await requireRoomFor(project, target, commit);
		const tags = [...(await tagsOf(checkout)).keys()].filter((ref) => !target.refs.has(ref));
		const trouble = target.isNew ? undefined : await troubleAt(context, project, target.address);
		if (trouble !== undefined && !target.owner) {
			throw new Error(
				`${trouble}\nNothing was pushed, and ${project.name} is still on GitHub. After that, run this again:\n  suede move ${project.name} ${target.path}`
			);
		}
		const invites = target.isNew || trouble !== undefined;
		const plan = { ...known, project, target, suede, commit, tags, invites };
		await requireMayPush(plan);
		return plan;
	});
}

interface Pushed {
	commit: string;
	/** False for a new repository that CI does not know yet, which was said when it was made. */
	hasCi: boolean;
}

/** Pushes everything, and sees that Suede can work there. `origin` is still GitHub after it. */
async function push(context: Context, plan: Plan): Promise<Pushed> {
	const { project, target, suede, commit, tags } = plan;
	const { checkout, base } = project;
	const { path, address, owner, visibility, access } = target;
	let hasCi = true;
	if (owner && access) {
		const made = await whileWorking('Making the repository', () =>
			tangled.createRepository(
				context,
				owner,
				path.split('/')[1] as string,
				visibility === 'private' ? 'private' : 'public'
			)
		);
		sayDone(`Made ${made.url}`);
		await giveAccess(context, access.place, access.key);
		if (made.ciTrouble !== null) {
			sayNoCi(project.name, made.ciTrouble);
			hasCi = false;
		}
		await requireSameHashes(project, path, await tangled.objectFormatOfNew(made));
	}
	if (plan.invites && owner) {
		await whileWorking('Adding Suede', () => tangled.invite(context, path, suede.did));
		sayDone(`Added ${suede.handle} as a collaborator`);
	}
	if (!(await remotesOf(checkout)).has(TANGLED)) {
		await git(checkout, 'remote', 'add', TANGLED, address);
	}
	const how = { cwd: checkout, remote: TANGLED, more: MAY_PUSH_BASE };
	if (target.refs.get(`refs/heads/${base}`) === commit) {
		await runGit('fetch', [TANGLED, base], how);
	} else {
		await whileWorking(`Pushing ${base}`, () =>
			runGit('push', [TANGLED, `${commit}:refs/heads/${base}`], how)
		);
		sayDone(`Pushed ${base}`);
	}
	if (tags.length > 0) {
		await whileWorking('Pushing the tags', () => runGit('push', [TANGLED, ...tags], how));
		sayDone(`Pushed ${plural(tags.length, 'tag')}`);
	}
	const trouble = await whileWorking('Trying whether Suede can work there', () =>
		troubleAt(context, project, address)
	);
	if (trouble !== undefined) throw new Error(trouble);
	sayDone('Suede can read and push there');
	return { commit, hasCi };
}

async function renameRemote(checkout: string, from: string, to: string): Promise<void> {
	if ((await remotesOf(checkout)).has(from)) await git(checkout, 'remote', 'rename', from, to);
}

/** Has the base branch follow what `origin` is now. */
async function followOrigin({ checkout, base }: Project): Promise<void> {
	await git(checkout, 'branch', '--quiet', `--set-upstream-to=origin/${base}`, base);
}

async function makeTangledOrigin(project: Project): Promise<void> {
	const { checkout } = project;
	if (!isOnTangled((await remotesOf(checkout)).get('origin'))) {
		await renameRemote(checkout, 'origin', GITHUB);
		await renameRemote(checkout, TANGLED, 'origin');
	}
	await followOrigin(project);
	sayDone('`origin` is Tangled now, and GitHub is the remote `github`');
}

/** The run of the project's CI for the commit, once it has ended; or how far it got in the time there is. */
async function waitForCi(
	context: Context,
	path: string,
	commit: string
): Promise<tangled.Pipeline | null> {
	const started = Date.now();
	const passed = () => (Date.now() - started) / 1000;
	let found = await tangled.pipelineOf(context, path, commit);
	while (passed() < (found ? LIMITS.end : LIMITS.start) && (!found || found.state === 'running')) {
		await sleep(LIMITS.between * 1000);
		found = await tangled.pipelineOf(context, path, commit);
	}
	return found;
}

export async function reportCi(
	context: Context,
	{ name, base }: Pick<Project, 'name' | 'base'>,
	{ path, hasSpindle }: Pick<tangled.Repository, 'path' | 'hasSpindle'>,
	commit: string
): Promise<void> {
	if (!hasSpindle) {
		console.log(`No CI runs for ${name}: ${path} has no spindle. ${chooseSpindle(path)}`);
		return;
	}
	const found = await whileWorking(`Waiting for CI on ${base}, for at most 5 minutes`, () =>
		waitForCi(context, path, commit)
	);
	if (!found) {
		console.log(`No CI has started for ${base}. See ${tangled.pageOf(path)}/pipelines`);
	} else if (found.state === 'unknown') {
		sayNoCi(
			name,
			`it does not know ${path}. To have CI run, choose the spindle again at ${found.link}`
		);
	} else if (found.state === 'running') {
		console.log(`CI on ${base} is still running. Its result will be at ${found.link}`);
	} else if (found.state === 'passed') {
		sayDone(`CI passed on ${base}: ${found.link}`);
	} else {
		const where = found.failed_step === null ? '' : ` in the step "${found.failed_step}"`;
		console.log(
			`${paint('red', '✗')} CI failed on ${base}${where}: ${found.link}\nHave Claude fix it:  suede delegate ${name} "Fix CI on Tangled"\nOr go back:          suede move ${name} --back`
		);
	}
}

/**
 * What is left once `origin` is Tangled. A second run does it again, and finds it done. `pushed` is what this run
 * pushed, or undefined when an earlier one did.
 */
async function finish(context: Context, project: Project, pushed?: Pushed): Promise<void> {
	const { checkout, base } = project;
	const commit = await git(checkout, 'rev-parse', `refs/remotes/origin/${base}`);
	if (await isSetup(checkout, commit)) {
		await requireOnBase(project);
		if (commit !== pushed?.commit) await requireNoEditSince(checkout, commit);
		await land(checkout, commit);
	}
	await askLocked(context, ['moved', '--', checkout]);
	const address = (await remotesOf(checkout)).get('origin') as string;
	const found = await tangled.lookUp(context, tangled.repositoryIn(address) as string);
	if (!found) {
		throw new Error(
			`Tangled does not show you ${address}. If it is private, sign in as an account that may see it, then run this again:\n  suede login <handle>`
		);
	}
	console.log(`${project.name} is on Tangled: ${found.url}`);
	if (pushed?.hasCi !== false) await reportCi(context, project, found, commit);
}

async function move(context: Context, project: Project, suede: Suede, { wanted, yes }: Asked) {
	const { name, checkout } = project;
	const remotes = await remotesOf(checkout);
	const started = remotes.get(TANGLED);
	if (!remotes.has('origin') && !(remotes.has(GITHUB) && isOnTangled(started))) {
		throw new Error(`${name} has no \`origin\`, so there is nothing to move.`);
	}
	let pushed: Pushed | undefined;
	if (remotes.has('origin')) {
		if (remotes.has(GITHUB)) {
			throw new Error(
				`${name} has a remote called ${GITHUB} already, which is the name that its \`origin\` gets. Nothing was changed. First:\n  git -C ${tildify(checkout)} remote rename ${GITHUB} <another name>`
			);
		}
		const plan = await makePlan(context, project, suede, wanted ?? started);
		if (started !== undefined && tangled.repositoryIn(started) !== plan.target.path) {
			throw new Error(
				`${name} has a remote called ${TANGLED} already, for ${started}. Nothing was changed. To move it to ${plan.target.path}, first:\n  git -C ${tildify(checkout)} remote remove ${TANGLED}`
			);
		}
		console.log(await describe(plan));
		if (!yes) {
			const agreed = await askYesOrNo(context, {
				message: `Move ${name} to ${plan.target.path}?`,
				missing: 'suede move needs your yes: add --yes'
			});
			if (!agreed) throw new Cancelled();
		}
		const { access } = plan.target;
		if (access) await agreeOnAccess(context, access.place, access.key);
		pushed = await push(context, plan).catch((error: Error) => {
			throw new Error(
				`${error.message}\n\n${name} is still on GitHub, and works as before. To finish the move:\n  suede move ${name} ${plan.target.path}`,
				{ cause: error }
			);
		});
	}
	await makeTangledOrigin(project);
	await finish(context, project, pushed);
}

/** Makes GitHub `origin` again. Pushes and deletes nothing. */
async function goBack(project: Project): Promise<void> {
	const { name, checkout, base } = project;
	const remotes = await remotesOf(checkout);
	if (!remotes.has(GITHUB)) {
		throw new Error(`${name} did not come from GitHub with \`suede move\`, so it cannot go back.`);
	}
	requireNoWorker(project);
	await whileWorking('Asking GitHub what it has', () =>
		runGit('fetch', [GITHUB, base], { cwd: checkout, remote: GITHUB })
	);
	if (isOnTangled(remotes.get('origin'))) await renameRemote(checkout, 'origin', TANGLED);
	await renameRemote(checkout, GITHUB, 'origin');
	await followOrigin(project);
	sayDone(`${name} is on GitHub again. Nothing was deleted: Tangled is the remote \`${TANGLED}\``);
	const both = [base, `refs/remotes/${TANGLED}/${base}`, '--not', `refs/remotes/origin/${base}`];
	const lacking = (await git(checkout, 'log', '--format=%h %s', ...both))
		.split('\n')
		.filter(Boolean);
	if (lacking.length > 0) {
		console.log(
			`GitHub lacks ${plural(lacking.length, 'commit')}:\n${lacking.map((line) => `  ${line}`).join('\n')}\nTo push what ${base} has:\n  SUEDE_ALLOW_PROTECTED_PUSH=1 git -C ${tildify(checkout)} push origin ${base}`
		);
	}
	console.log(`To move again: suede move ${name}`);
}

interface Asked {
	/** The repository on Tangled, as the person names it. */
	wanted: string | undefined;
	yes: boolean;
}

export async function runMove(context: Context, words: string[], flags: Flags): Promise<void> {
	// In a project's own folder its name can be left out.
	const [name, wanted] =
		words.length === 1 && words[0]?.includes('/') ? [undefined, words[0]] : words;
	const overview = await readOverview(context);
	const project = await pickProject(context, overview, name, {
		command: 'move',
		message: 'Move which project?'
	});
	if (flags.back) {
		await goBack(project);
		return;
	}
	const { origin } = Object.fromEntries(await remotesOf(project.checkout));
	if (isOnTangled(origin)) {
		await finish(context, project);
		return;
	}
	const suede = overview.suede_on_tangled;
	if (!suede) {
		throw new Error(
			'Suede has no account on Tangled yet, so it could not work there. Nothing was changed. First:\n  suede setup --tangled <handle> --key <path>'
		);
	}
	await move(context, project, suede, { wanted, yes: Boolean(flags.yes) });
}
