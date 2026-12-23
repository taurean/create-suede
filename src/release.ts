import type { Flags } from './args.ts';
import { askYesOrNo, choose } from './ask.ts';
import { nextChronver, todayChronver } from './chronver.ts';
import { Exit, type Context } from './context.ts';
import { askLocked, runLocked, waitingOutCtrlC } from './locked-copy.ts';
import { pickProject, readOverview, type Project } from './projects.ts';
import { whileWorking } from './style.ts';
import {
	bumpSemver,
	SEMVER_LEVELS,
	type SemverLevel,
	VERSIONING_CHOICES,
	type Versioning
} from './versioning.ts';

/** The newest release. */
interface Tagged {
	tag: string;
	commit: string;
	/** The publish command that its own `suede.json` names. */
	command: string | null;
	on_origin: boolean;
	/** Why nothing in it may run or be pushed: it never merged. */
	stray: string | null;
	published: boolean;
}

/** What `notes --json` in `plugin/scripts/suede/notes.py` prints. */
export interface NextRelease {
	/** The base branch's last commit on origin. */
	commit: string;
	/** The newest release tag. */
	last: string | null;
	/** That tag, else the version in `package.json`. */
	version: string | null;
	/** The version in `package.json`, when it is ahead of the newest tag. */
	ready: string | null;
	tags: string[];
	versioning: Versioning | null;
	notes: string[];
	/** The publish command that `suede.json` on the base branch names. */
	command: string | null;
	tagged: Tagged | null;
}

const LEVEL_HINTS: Record<SemverLevel, string> = {
	patch: 'small fixes',
	minor: 'something new',
	major: 'breaking changes'
};

function isLevel(word: string | undefined): word is SemverLevel {
	return SEMVER_LEVELS.includes(word as SemverLevel);
}

/** Reads `[project] [patch|minor|major]`; one word that is a level is about the project someone is in. */
function readWords([first, second]: string[]): { name?: string; level?: SemverLevel } {
	if (second === undefined && isLevel(first)) return { level: first };
	if (second !== undefined && !isLevel(second)) {
		throw new Error(`Use one of ${SEMVER_LEVELS.join(', ')}, not "${second}".`);
	}
	return { name: first, level: second };
}

/** `src/bin/suede.ts` refuses a Claude session only without `--root`. */
export function refuseSuede({ suedeActs }: Context, command: 'release' | 'publish'): void {
	if (!suedeActs) return;
	throw new Error(
		`suede ${command} is for the person only, and Suede acts here. Ask the person to run it in their own terminal.`
	);
}

export async function readNext(
	context: Context,
	command: 'release' | 'publish',
	words: string[]
): Promise<{ project: Project; level: SemverLevel | undefined; next: NextRelease }> {
	const { name, level } = readWords(words);
	const project = await pickProject(context, await readOverview(context), name, {
		command,
		message: command === 'release' ? 'Release which project?' : 'Publish which project?'
	});
	const said = await whileWorking('Reading what has merged', () =>
		askLocked(context, ['notes', project.name, '--json'])
	);
	const next = JSON.parse(said) as NextRelease;
	const { tagged } = next;
	// One that others put on origin, and that nothing here would run, may be from a branch of its own.
	const isOut = tagged?.on_origin && (tagged.published || !tagged.command);
	if (tagged?.stray && !isOut) throw new Error(tagged.stray);
	return { project, level, next };
}

/** Asks how the project's versions work, and keeps the answer. */
async function chooseVersioning(context: Context, { name }: Project): Promise<Versioning> {
	const versioning = await choose(context, {
		message: `How do ${name}'s versions work?`,
		missing: `Suede cannot tell how ${name}'s versions work. Say it once in your own terminal: suede config ${name}`,
		options: VERSIONING_CHOICES
	});
	await askLocked(context, ['versioning', name, versioning]);
	return versioning;
}

async function chooseVersion(
	context: Context,
	project: Project,
	next: NextRelease,
	command: string,
	level: SemverLevel | undefined
): Promise<string> {
	const { name } = project;
	const plain = (version: string) => version.replace(/^v/, '');
	// A project whose tags start with a `v` keeps that.
	const prefix = next.last?.startsWith('v') ? 'v' : '';
	if (next.ready) {
		if (level) {
			throw new Error(
				`package.json of ${name} says ${next.ready} already, which is ahead of ${next.last ?? 'any release'}, so it takes no ${level}: suede ${command} ${name}`
			);
		}
		return prefix + plain(next.ready);
	}
	const versioning = next.versioning ?? (await chooseVersioning(context, project));
	if (versioning === 'chronver') {
		if (level) throw new Error(`${name} has versions by date, so it takes no ${level}.`);
		return prefix + nextChronver(todayChronver(), next.tags.map(plain));
	}
	const current = plain(next.version ?? '0.0.0');
	const bumped = (by: SemverLevel) => prefix + bumpSemver(current, by);
	return bumped(
		level ??
			(await choose(context, {
				message: `How big is the change since ${next.version ?? 'the start'}?`,
				missing: `suede ${command} needs patch, minor or major: suede ${command} ${name} patch`,
				options: SEMVER_LEVELS.map((value) => ({
					value,
					label: `${value}  ${bumped(value)}`,
					hint: LEVEL_HINTS[value]
				}))
			}))
	);
}

/** Shows what has merged, and settles the version that it gets. */
export async function settleVersion(
	context: Context,
	command: 'release' | 'publish',
	project: Project,
	next: NextRelease,
	level: SemverLevel | undefined
): Promise<string> {
	if (next.notes.length === 0) {
		throw new Error(`Nothing has merged in ${project.name} since ${next.last}.`);
	}
	console.log(`Merged in ${project.name}${next.last ? ` since ${next.last}` : ''}:`);
	for (const note of next.notes) console.log(`- ${note}`);
	return chooseVersion(context, project, next, command, level);
}

/** Runs what tags, and for a publish more, on this terminal. It says itself what became of it. */
export function runAgreed(context: Context, args: string[]): void {
	const code = waitingOutCtrlC(() => runLocked(context, args));
	if (code !== 0) throw new Exit(code);
}

export async function runRelease(context: Context, words: string[], flags: Flags): Promise<void> {
	refuseSuede(context, 'release');
	const { project, level, next } = await readNext(context, 'release', words);
	const { name } = project;
	const { tagged } = next;
	const isPushLeft = tagged !== null && !tagged.on_origin;
	const version = isPushLeft
		? tagged.tag
		: await settleVersion(context, 'release', project, next, level);
	const what = isPushLeft
		? `${name} ${version} is tagged on this Mac, but the tag is not on origin. Push it?`
		: `Tag ${name} ${version} and push the tag?`;
	if (flags['dry-run']) {
		console.log(
			`Would ${isPushLeft ? 'push the tag' : 'tag'} ${name} ${version}. Nothing changed.`
		);
		return;
	}
	const yes =
		flags.yes === true ||
		(await askYesOrNo(context, {
			message: what,
			missing: `suede release asks before it tags. To say yes: suede release ${[name, ...(level ? [level] : [])].join(' ')} --yes`
		}));
	if (!yes) {
		console.log(isPushLeft ? 'Nothing pushed.' : 'Nothing tagged.');
		return;
	}
	runAgreed(context, [
		'release',
		name,
		version,
		'--commit',
		isPushLeft ? tagged.commit : next.commit
	]);
}
